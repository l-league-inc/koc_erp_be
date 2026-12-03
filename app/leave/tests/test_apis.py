from datetime import datetime
from unittest.mock import patch
from urllib.parse import urlencode

from asgiref.sync import sync_to_async
from django.conf import settings
from django.contrib.auth import get_user_model
from django.test import TestCase
from ninja.errors import HttpError
from ninja.testing import TestAsyncClient

from leave.api import router
from notification.models import Notification
from user.utils import get_access_token
from workspace.models import Database, Property, RecordActivity, Workspace, WorkspaceMember
from workspace.seed import seed_koc_workspace
from workspace.utils import create_record, delete_record, update_record

User = get_user_model()

NOW = datetime(2026, 11, 26, 9, 0, 0)


def _options(*names: str) -> dict:
    return {"options": [{"id": f"o{index}", "name": name, "color": "gray"} for index, name in enumerate(names)]}


class LeaveApiTests(TestCase):
    def setUp(self):
        self.client = TestAsyncClient(router)
        self.owner = User.objects.create_user(
            email="ceo@example.com",
            password="password1234!",
            status=User.UserStatusChoice.ACTIVE,
            name="김대표",
        )
        seed_koc_workspace()
        self.workspace = Workspace.objects.get(slug="koc")
        self.member = User.objects.create_user(
            email="member@example.com",
            password="password1234!",
            status=User.UserStatusChoice.ACTIVE,
            name="이멤버",
        )
        WorkspaceMember.objects.create(
            workspace=self.workspace,
            user=self.member,
            role=WorkspaceMember.Role.MEMBER,
        )
        self.employees, self.leave = self._tables()
        self.owner_row = self._person("김대표", self.owner.email, "2020-01-02")
        self.member_row = self._person("이멤버", self.member.email, "2024-03-02")

    def headers(self, user=None):
        user = user or self.member
        token, _expires = get_access_token({"user_id": user.id, "env": settings.DJANGO_ENV_NAME})
        return {"Authorization": f"Bearer {token}"}

    def _tables(self) -> tuple[Database, Database]:
        employees = Database.objects.create(workspace=self.workspace, name="임직원", slug="employees")
        for name, slug, prop_type, config in (
            ("이름", "title", Property.Type.TITLE, {}),
            ("사내 이메일", "email", Property.Type.EMAIL, {}),
            ("입사일", "hired_on", Property.Type.DATE, {}),
            ("재직상태", "employment_status", Property.Type.STATUS, _options("재직", "휴직", "퇴사")),
        ):
            Property.objects.create(database=employees, name=name, slug=slug, type=prop_type, config=config)
        leave = Database.objects.create(workspace=self.workspace, name="휴가", slug="leave")
        relation = {"database_id": employees.id}
        for name, slug, prop_type, config in (
            ("휴가신청명", "title", Property.Type.TITLE, {}),
            ("사용일수", "days", Property.Type.NUMBER, {}),
            ("승인상태", "approval_status", Property.Type.STATUS, _options("대기", "승인", "반려")),
            ("승인자", "approver", Property.Type.RELATION, relation),
            ("시작일", "start_date", Property.Type.DATE, {}),
            ("임직원", "employee", Property.Type.RELATION, relation),
            ("종료일", "end_date", Property.Type.DATE, {}),
            ("휴가사유", "reason", Property.Type.TEXT, {}),
            ("휴가유형", "leave_type", Property.Type.SELECT, _options("연차", "반차", "병가")),
        ):
            Property.objects.create(database=leave, name=name, slug=slug, type=prop_type, config=config)
        return employees, leave

    def _person(self, title: str, email: str, hired_on: str) -> dict:
        return create_record(
            self.owner,
            self.employees.id,
            {"title": title, "values": {"email": email, "hired_on": hired_on, "employment_status": "재직"}},
            RecordActivity.Source.USER,
        )

    async def _balance(self, user=None, **params):
        query = "&".join(f"{key}={value}" for key, value in params.items())
        with patch("leave.service.timezone.now", return_value=NOW):
            response = await self.client.get(
                f"/balance?workspace_id={self.workspace.id}{'&' + query if query else ''}",
                headers=self.headers(user),
            )
        self.assertEqual(response.status_code, 200, response.json())
        return response.json()

    async def _request(self, leave_type: str, start: str, end: str | None = None, user=None):
        payload = {"workspace_id": self.workspace.id, "leave_type": leave_type, "start_date": start}
        if end:
            payload["end_date"] = end
        return await self.client.post("/request", json=payload, headers=self.headers(user))

    async def _decide(self, record_id: int, decision: str, user=None):
        return await self.client.post(
            "/decide",
            json={"workspace_id": self.workspace.id, "record_id": record_id, "decision": decision},
            headers=self.headers(user or self.owner),
        )

    async def test_request_then_approve_moves_days_from_pending_to_used(self):
        before = await self._balance()
        self.assertEqual(before["basis"], "hire_date")
        self.assertEqual(before["period_start"], "2026-03-02")
        self.assertEqual(before["period_end"], "2027-03-01")
        self.assertEqual(float(before["total_days"]), 15)
        self.assertEqual(float(before["available_days"]), 15)

        requested = await self._request("연차", "2026-12-01", "2026-12-03")
        self.assertEqual(requested.status_code, 200, requested.json())
        body = requested.json()
        record_id = body["leave"]["record_id"]
        self.assertEqual(body["leave"]["approval_status"], "대기")
        self.assertEqual(float(body["leave"]["days"]), 3)
        self.assertEqual(body["leave"]["employee_id"], self.member_row["id"])
        self.assertEqual(body["leave"]["title"], "2026.12.01 이멤버 연차")
        self.assertEqual(float(body["balance"]["pending_days"]), 3)
        self.assertEqual(float(body["balance"]["remaining_days"]), 15)
        self.assertEqual(float(body["balance"]["available_days"]), 12)
        asked = await Notification.objects.filter(user=self.owner, metadata__kind="leave").afirst()
        self.assertIsNotNone(asked)
        self.assertEqual(asked.metadata["record_id"], record_id)

        forbidden = await self._decide(record_id, "승인", user=self.member)
        self.assertEqual(forbidden.status_code, 403)

        approved = await self._decide(record_id, "승인")
        self.assertEqual(approved.status_code, 200, approved.json())
        self.assertEqual(approved.json()["leave"]["approval_status"], "승인")
        self.assertEqual(approved.json()["leave"]["approver_id"], self.owner_row["id"])
        self.assertEqual(float(approved.json()["balance"]["used_days"]), 3)
        self.assertEqual(float(approved.json()["balance"]["pending_days"]), 0)
        self.assertEqual(float(approved.json()["balance"]["remaining_days"]), 12)
        told = await Notification.objects.filter(user=self.member, metadata__kind="leave_decision").afirst()
        self.assertIsNotNone(told)
        self.assertEqual(told.metadata["decision"], "승인")

        again = await self._decide(record_id, "반려")
        self.assertEqual(again.status_code, 409)

        with self.assertRaises(HttpError) as locked:
            await sync_to_async(update_record)(
                self.member,
                record_id,
                {"values": {"end_date": "2026-12-01"}},
                RecordActivity.Source.USER,
            )
        self.assertEqual(locked.exception.status_code, 403)
        with self.assertRaises(HttpError) as kept:
            await sync_to_async(delete_record)(self.member, record_id)
        self.assertEqual(kept.exception.status_code, 403)

    async def test_requests_over_the_balance_are_rejected_and_rejection_frees_days(self):
        await sync_to_async(update_record)(
            self.owner,
            self.member_row["id"],
            {"values": {"hired_on": "2026-09-01"}},
            RecordActivity.Source.USER,
        )
        # 2026-12-01 기준 월 만근 3일
        too_many = await self._request("연차", "2026-12-01", "2026-12-04")
        self.assertEqual(too_many.status_code, 409)
        self.assertIn("신청 가능 3일", too_many.json()["detail"])

        fits = await self._request("연차", "2026-12-01", "2026-12-03")
        self.assertEqual(fits.status_code, 200, fits.json())
        self.assertEqual(float(fits.json()["balance"]["available_days"]), 0)

        half = await self._request("반차", "2026-12-04")
        self.assertEqual(half.status_code, 409)

        rejected = await self._decide(fits.json()["leave"]["record_id"], "반려")
        self.assertEqual(rejected.status_code, 200, rejected.json())
        self.assertEqual(float(rejected.json()["balance"]["available_days"]), 3)

        half = await self._request("반차", "2026-12-04")
        self.assertEqual(half.status_code, 200, half.json())
        self.assertEqual(float(half.json()["leave"]["days"]), 0.5)

    async def test_morning_and_afternoon_half_days_count_half_each(self):
        # 표에는 예전 '반차'만 있어도 신청할 때 오전반차·오후반차 선택지가 붙습니다.
        morning = await self._request("오전반차", "2026-12-01")
        self.assertEqual(morning.status_code, 200, morning.json())
        self.assertEqual(morning.json()["leave"]["leave_type"], "오전반차")
        self.assertEqual(float(morning.json()["leave"]["days"]), 0.5)
        self.assertIn("오전반차", morning.json()["leave"]["title"])

        afternoon = await self._request("오후반차", "2026-12-02")
        self.assertEqual(afternoon.status_code, 200, afternoon.json())
        self.assertEqual(float(afternoon.json()["balance"]["pending_days"]), 1)

        legacy = await self._request("반차", "2026-12-03")
        self.assertEqual(legacy.status_code, 200, legacy.json())
        self.assertEqual(float(legacy.json()["balance"]["pending_days"]), 1.5)

        two_days = await self._request("오후반차", "2026-12-07", "2026-12-08")
        self.assertEqual(two_days.status_code, 400)
        self.assertEqual(two_days.json()["detail"], "반차는 하루만 신청할 수 있습니다.")

        names = {
            option["name"]
            for option in (
                await sync_to_async(lambda: self.leave.properties.get(slug="leave_type").config)()
            )["options"]
        }
        self.assertTrue({"연차", "오전반차", "오후반차", "반차"} <= names)

    async def _preview(self, leave_type: str, start: str, end: str | None = None, user=None):
        params = {"workspace_id": self.workspace.id, "leave_type": leave_type, "start_date": start}
        if end:
            params["end_date"] = end
        return await self.client.get(f"/preview?{urlencode(params)}", headers=self.headers(user))

    async def test_preview_counts_days_without_saving(self):
        await sync_to_async(update_record)(
            self.owner,
            self.member_row["id"],
            {"values": {"hired_on": "2026-09-01"}},
            RecordActivity.Source.USER,
        )
        # 2026-12-01 기준 월 만근 3일. 12/1(화)~12/3(목)은 평일 3일
        fits = await self._preview("연차", "2026-12-01", "2026-12-03")
        self.assertEqual(fits.status_code, 200, fits.json())
        body = fits.json()
        self.assertEqual(body["days"], 3)
        self.assertTrue(body["deductible"])
        self.assertEqual(body["end_date"], "2026-12-03")
        self.assertEqual(body["balance"]["available_days"], 3)
        self.assertEqual(body["available_after"], 0)
        self.assertTrue(body["can_request"])
        self.assertEqual(body["message"], "")

        # 주말을 끼면 평일만 셉니다. 12/4(금)~12/7(월)은 2일
        weekend = await self._preview("연차", "2026-12-04", "2026-12-07")
        self.assertEqual(weekend.json()["days"], 2)

        too_many = await self._preview("연차", "2026-12-01", "2026-12-04")
        self.assertEqual(too_many.status_code, 200)
        self.assertFalse(too_many.json()["can_request"])
        self.assertEqual(too_many.json()["available_after"], -1)
        self.assertEqual(
            too_many.json()["message"], "남은 연차가 부족합니다. 신청 가능 3일, 신청 4일입니다."
        )

        half = await self._preview("오전반차", "2026-12-01")
        self.assertEqual(half.json()["days"], 0.5)
        self.assertEqual(half.json()["available_after"], 2.5)

        sick = await self._preview("병가", "2026-12-01", "2026-12-02")
        self.assertEqual(sick.status_code, 200, sick.json())
        self.assertFalse(sick.json()["deductible"])
        self.assertIsNone(sick.json()["balance"])
        self.assertIsNone(sick.json()["available_after"])
        self.assertTrue(sick.json()["can_request"])

        self.assertFalse(
            await sync_to_async(self.leave.records.exists)()
        )

    async def test_preview_rejects_bad_ranges_and_unknown_types(self):
        backwards = await self._preview("연차", "2026-12-03", "2026-12-01")
        self.assertEqual(backwards.status_code, 400)
        self.assertEqual(backwards.json()["detail"], "휴가 종료일은 시작일보다 빠를 수 없습니다.")

        weekend = await self._preview("연차", "2026-12-05", "2026-12-06")
        self.assertEqual(weekend.status_code, 400)
        self.assertEqual(weekend.json()["detail"], "휴가 기간에 평일이 없습니다.")

        half = await self._preview("오후반차", "2026-12-01", "2026-12-02")
        self.assertEqual(half.status_code, 400)

        unknown = await self._preview("안식년", "2026-12-01")
        self.assertEqual(unknown.status_code, 400)
        self.assertEqual(unknown.json()["detail"], "휴가유형에 없는 값입니다.")

    async def test_table_writes_follow_the_same_rules(self):
        with self.assertRaises(HttpError) as self_approved:
            await sync_to_async(create_record)(
                self.member,
                self.leave.id,
                {
                    "title": "몰래 승인",
                    "values": {
                        "employee": [self.member_row["id"]],
                        "leave_type": "연차",
                        "start_date": "2026-12-01",
                        "approval_status": "승인",
                    },
                },
                RecordActivity.Source.USER,
            )
        self.assertEqual(self_approved.exception.status_code, 403)

        with self.assertRaises(HttpError) as other:
            await sync_to_async(create_record)(
                self.member,
                self.leave.id,
                {
                    "title": "남의 휴가",
                    "values": {"employee": [self.owner_row["id"]], "leave_type": "연차", "start_date": "2026-12-01"},
                },
                RecordActivity.Source.USER,
            )
        self.assertEqual(other.exception.status_code, 403)

        saved = await sync_to_async(create_record)(
            self.member,
            self.leave.id,
            {
                "title": "표에서 신청",
                "values": {
                    "employee": [self.member_row["id"]],
                    "leave_type": "연차",
                    "start_date": "2026-12-03",
                    "end_date": "2026-12-04",
                    "days": 0.5,
                },
            },
            RecordActivity.Source.AGENT,
        )
        self.assertEqual(saved["values"]["approval_status"], "대기")
        self.assertEqual(saved["values"]["days"], "2")

        with self.assertRaises(HttpError) as agent_approval:
            await sync_to_async(update_record)(
                self.owner,
                saved["id"],
                {"values": {"approval_status": "승인"}},
                RecordActivity.Source.AGENT,
            )
        self.assertEqual(agent_approval.exception.status_code, 403)

        approved = await sync_to_async(update_record)(
            self.owner,
            saved["id"],
            {"values": {"approval_status": "승인"}},
            RecordActivity.Source.USER,
        )
        self.assertEqual(approved["values"]["approval_status"], "승인")
        balance = await self._balance()
        self.assertEqual(float(balance["used_days"]), 2)

        await sync_to_async(delete_record)(self.owner, saved["id"])
        balance = await self._balance()
        self.assertEqual(float(balance["used_days"]), 0)

    async def test_owner_grants_extra_days_and_can_cancel(self):
        payload = {"workspace_id": self.workspace.id, "employee_id": self.member_row["id"], "days": 2, "reason": "포상"}
        denied = await self.client.post("/grant", json=payload, headers=self.headers())
        self.assertEqual(denied.status_code, 403)
        with patch("leave.service.timezone.now", return_value=NOW):
            granted = await self.client.post("/grant", json=payload, headers=self.headers(self.owner))
        self.assertEqual(granted.status_code, 201, granted.json())
        self.assertEqual(granted.json()["granted_on"], "2026-11-26")
        self.assertEqual(granted.json()["employee_id"], self.member_row["id"])
        balance = await self._balance()
        self.assertEqual(float(balance["granted_days"]), 2)
        self.assertEqual(float(balance["total_days"]), 17)
        note = await Notification.objects.filter(user=self.member, metadata__kind="leave_grant").afirst()
        self.assertIsNotNone(note)

        half_step = await self.client.post(
            "/grant", json={**payload, "days": 0.3}, headers=self.headers(self.owner)
        )
        self.assertEqual(half_step.status_code, 400)

        mine = await self.client.get(f"/grants?workspace_id={self.workspace.id}", headers=self.headers())
        self.assertEqual(mine.status_code, 200, mine.json())
        self.assertEqual(len(mine.json()), 1)

        grant_id = granted.json()["id"]
        member_cancel = await self.client.delete(
            f"/grant/{grant_id}?workspace_id={self.workspace.id}", headers=self.headers()
        )
        self.assertEqual(member_cancel.status_code, 403)
        cancelled = await self.client.delete(
            f"/grant/{grant_id}?workspace_id={self.workspace.id}", headers=self.headers(self.owner)
        )
        self.assertEqual(cancelled.status_code, 204)
        balance = await self._balance()
        self.assertEqual(float(balance["total_days"]), 15)

    async def test_policy_switch_recalculates_the_period(self):
        await sync_to_async(update_record)(
            self.owner,
            self.member_row["id"],
            {"values": {"hired_on": "2025-07-01"}},
            RecordActivity.Source.USER,
        )
        policy = await self.client.get(f"/policy?workspace_id={self.workspace.id}", headers=self.headers())
        self.assertEqual(policy.json()["basis"], "hire_date")
        self.assertIsNone(policy.json()["updated_at"])
        hire = await self._balance()
        self.assertEqual(hire["period_start"], "2026-07-01")
        self.assertEqual(float(hire["statutory_days"]), 15)

        body = {"workspace_id": self.workspace.id, "basis": "fiscal_year"}
        denied = await self.client.put("/policy", json=body, headers=self.headers())
        self.assertEqual(denied.status_code, 403)
        changed = await self.client.put("/policy", json=body, headers=self.headers(self.owner))
        self.assertEqual(changed.status_code, 200, changed.json())
        self.assertEqual(changed.json()["basis"], "fiscal_year")

        fiscal = await self._balance()
        self.assertEqual(fiscal["basis"], "fiscal_year")
        self.assertEqual(fiscal["period_start"], "2026-01-01")
        self.assertEqual(fiscal["period_end"], "2026-12-31")
        # 비례 8일 + 2026년 월 만근 6일
        self.assertEqual(float(fiscal["statutory_days"]), 14)

    async def test_other_types_are_recorded_without_deduction_and_others_balance_is_private(self):
        sick = await self._request("병가", "2026-12-01", "2026-12-02")
        self.assertEqual(sick.status_code, 200, sick.json())
        self.assertEqual(float(sick.json()["leave"]["days"]), 2)
        self.assertEqual(float(sick.json()["balance"]["pending_days"]), 0)
        self.assertEqual(float(sick.json()["balance"]["available_days"]), 15)

        with patch("leave.service.timezone.now", return_value=NOW):
            peek = await self.client.get(
                f"/balance?workspace_id={self.workspace.id}&employee_id={self.owner_row['id']}",
                headers=self.headers(),
            )
            everyone_denied = await self.client.get(
                f"/balances?workspace_id={self.workspace.id}", headers=self.headers()
            )
            everyone = await self.client.get(
                f"/balances?workspace_id={self.workspace.id}", headers=self.headers(self.owner)
            )
        self.assertEqual(peek.status_code, 403)
        self.assertEqual(everyone_denied.status_code, 403)
        self.assertEqual(everyone.status_code, 200, everyone.json())
        self.assertEqual(
            {row["employee_title"] for row in everyone.json()},
            {"김대표", "이멤버"},
        )
        member = await self._balance(self.owner, employee_id=self.member_row["id"])
        self.assertEqual(member["employee_title"], "이멤버")
        owner = await self._balance(self.owner)
        # 2020-01-02 입사, 2026-11-26 기준 근속 6년 → 15 + 2
        self.assertEqual(float(owner["statutory_days"]), 17)
