from datetime import datetime, timedelta
from typing import Any
from unittest.mock import patch

from asgiref.sync import sync_to_async
from django.conf import settings
from django.contrib.auth import get_user_model
from django.test import TestCase
from django.utils import timezone
from ninja.errors import HttpError
from ninja.testing import TestAsyncClient

from assistant.models import Workbot, WorkbotRun
from dashboard.api import router
from leave.guard import ensure_leave_properties
from mail.crypto import encrypt_secret
from mail.models import MailDigest, MailMessage, UserMailAccount
from user.utils import get_access_token
from workspace.models import Database, PropertyValue, Record, RecordActivity, Workspace, WorkspaceMember
from workspace.pages import seed_koc_pages
from workspace.utils import apply_values, create_record

User = get_user_model()

# 픽스처 데이터와 겹치지 않는 평일입니다.
NOW = datetime(2027, 1, 5, 10, 0, 0)
TODAY = "2027-01-05"


class DashboardTestCase(TestCase):
    def setUp(self):
        self.client = TestAsyncClient(router)
        self.owner = User.objects.create_user(
            email="ceo@example.com",
            password="password1234!",
            status=User.UserStatusChoice.ACTIVE,
            name="김대표",
        )
        self.member = User.objects.create_user(
            email="member@example.com",
            password="password1234!",
            status=User.UserStatusChoice.ACTIVE,
            name="이멤버",
        )
        seed_koc_pages()
        self.workspace = Workspace.objects.get(slug="koc")
        self.assertEqual(
            WorkspaceMember.objects.get(workspace=self.workspace, user=self.owner).role,
            WorkspaceMember.Role.OWNER,
        )
        self.owner_row = self._row(
            "employees",
            "김대표",
            {"email": self.owner.email, "hired_on": "2020-01-02", "employment_status": "재직"},
        )
        self.member_row = self._row(
            "employees",
            "이멤버",
            {"email": self.member.email, "hired_on": "2024-03-02", "employment_status": "재직"},
        )

    def db(self, slug: str) -> Database:
        return Database.objects.get(workspace=self.workspace, slug=slug)

    def _row(self, slug: str, title: str, values: dict[str, Any]) -> Record:
        """저장 규칙을 거치지 않고 레코드를 바로 만듭니다."""
        database = self.db(slug)
        record = Record.objects.create(database=database, title=title, created_by=self.owner)
        title_slug = database.properties.get(type="title").slug
        apply_values(record, {title_slug: title, **values})
        return record

    def headers(self, user=None) -> dict[str, str]:
        user = user or self.owner
        token, _expires = get_access_token({"user_id": user.id, "env": settings.DJANGO_ENV_NAME})
        return {"Authorization": f"Bearer {token}"}

    async def get(self, path: str, user=None, *, now: datetime | None = NOW):
        separator = "&" if "?" in path else "?"
        url = f"{path}{separator}workspace_id={self.workspace.id}"
        if now is None:
            return await self.client.get(url, headers=self.headers(user))
        with patch("dashboard.service.timezone.now", return_value=now):
            return await self.client.get(url, headers=self.headers(user))


class SummaryTests(DashboardTestCase):
    def _attendance(self, employee: Record, check_in: str | None, check_out: str | None = None) -> Record:
        values: dict[str, Any] = {"work_date": TODAY, "employee": [employee.id]}
        if check_in:
            values["check_in"] = f"{TODAY}T{check_in}:00"
        if check_out:
            values["check_out"] = f"{TODAY}T{check_out}:00"
        return self._row("attendance", f"{employee.title} 출근", values)

    def _leave(self, employee: Record, status: str, start: str, end: str | None = None) -> Record:
        values: dict[str, Any] = {
            "employee": [employee.id],
            "approval_status": status,
            "leave_type": "연차",
            "start_date": start,
        }
        if end:
            values["end_date"] = end
        ensure_leave_properties(self.db("leave"))
        return self._row("leave", f"{employee.title} 휴가 {start}", values)

    def _active_count(self) -> int:
        employees = self.db("employees")
        total = Record.objects.filter(database=employees).count()
        resigned = PropertyValue.objects.filter(
            property__database=employees, property__slug="employment_status", text_value="퇴사"
        ).count()
        return total - resigned

    async def test_headcount_counts_clocked_in_working_and_on_leave(self):
        resigned = await sync_to_async(self._row)(
            "employees", "박퇴사", {"employment_status": "퇴사"}
        )
        third = await sync_to_async(self._row)("employees", "최근무", {"employment_status": "재직"})
        on_leave = await sync_to_async(self._row)("employees", "정휴가", {"employment_status": "재직"})
        await sync_to_async(self._attendance)(self.owner_row, "09:00")
        await sync_to_async(self._attendance)(self.member_row, "08:30", "18:00")
        await sync_to_async(self._attendance)(resigned, "09:10")
        await sync_to_async(self._attendance)(third, None)
        await sync_to_async(self._leave)(on_leave, "승인", "2027-01-04", "2027-01-06")
        await sync_to_async(self._leave)(third, "대기", TODAY)
        await sync_to_async(self._leave)(self.member_row, "승인", "2027-01-06")

        response = await self.get("/summary")
        self.assertEqual(response.status_code, 200, response.json())
        data = response.json()
        self.assertEqual(data["date"], TODAY)
        self.assertTrue(data["is_manager"])
        attendance = data["attendance"]
        self.assertEqual(attendance["employee_count"], await sync_to_async(self._active_count)())
        self.assertEqual(attendance["clocked_in_count"], 2)
        self.assertEqual(attendance["working_count"], 1)
        self.assertEqual(attendance["on_leave_count"], 1)
        self.assertEqual(attendance["on_leave"][0]["employee_title"], "정휴가")
        self.assertEqual(attendance["on_leave"][0]["start_date"], "2027-01-04")
        self.assertEqual(attendance["on_leave"][0]["end_date"], "2027-01-06")

    async def test_single_day_leave_without_end_date_covers_only_that_day(self):
        await sync_to_async(self._leave)(self.member_row, "승인", TODAY)
        today = (await self.get("/summary")).json()["attendance"]
        tomorrow = (await self.get("/summary", now=NOW + timedelta(days=1))).json()["attendance"]
        self.assertEqual(today["on_leave_count"], 1)
        self.assertEqual(today["on_leave"][0]["end_date"], TODAY)
        self.assertEqual(tomorrow["on_leave_count"], 0)

    async def test_pending_counts_for_manager_and_member(self):
        before = (await self.get("/summary")).json()["pending"]
        await sync_to_async(self._leave)(self.member_row, "대기", "2027-02-01")
        await sync_to_async(self._leave)(self.member_row, "승인", "2027-02-03")
        await sync_to_async(self._row)(
            "expense_request", "택시비", {"employee": [self.member_row.id], "approval_status": "대기"}
        )
        await sync_to_async(self._row)(
            "purchase_request", "인버터 10개", {"employee": [self.member_row.id], "approval_status": "대기"}
        )
        await sync_to_async(self._row)(
            "purchase_request", "배터리", {"employee": [self.member_row.id], "approval_status": "반려"}
        )
        await sync_to_async(self._row)("after_service", "새 A/S 접수", {"status": "접수"})
        await sync_to_async(self._row)(
            "after_service", "배정된 A/S", {"status": "접수", "handler": [self.owner_row.id]}
        )
        await sync_to_async(self._row)("after_service", "끝난 A/S", {"status": "종결"})
        owner_bot = await Workbot.objects.acreate(
            workspace=self.workspace, owner=self.owner, name="대표 봇", schedule="0 9 * * *", database_slug="tasks"
        )
        member_bot = await Workbot.objects.acreate(
            workspace=self.workspace, owner=self.member, name="멤버 봇", schedule="0 9 * * *", database_slug="tasks"
        )
        await WorkbotRun.objects.acreate(workbot=owner_bot, status=WorkbotRun.Status.WAITING)
        await WorkbotRun.objects.acreate(workbot=member_bot, status=WorkbotRun.Status.WAITING)
        await WorkbotRun.objects.acreate(workbot=member_bot, status=WorkbotRun.Status.SUCCESS)

        manager = (await self.get("/summary")).json()["pending"]
        counts = {item["key"]: item for item in manager["items"]}
        old = {item["key"]: item["count"] for item in before["items"]}
        self.assertEqual(
            [item["key"] for item in manager["items"]],
            ["forms", "workbot_runs", "after_service", "purchase_requests"],
        )
        self.assertEqual(counts["forms"]["count"], old["forms"] + 2)
        self.assertEqual(counts["forms"]["breakdown"]["expense"], 1)
        self.assertEqual(counts["forms"]["description"], "휴가, 지출 신청서, 출장 신청, 출장 취소 요청이 확인을 기다립니다.")
        self.assertEqual(counts["workbot_runs"]["count"], 2)
        self.assertEqual(counts["after_service"]["count"], old["after_service"] + 1)
        self.assertEqual(counts["purchase_requests"]["count"], 1)
        self.assertEqual(manager["total"], sum(item["count"] for item in manager["items"]))

        member = (await self.get("/summary", self.member)).json()
        self.assertFalse(member["is_manager"])
        mine = {item["key"]: item["count"] for item in member["pending"]["items"]}
        self.assertEqual(mine["forms"], 0)
        self.assertEqual(mine["purchase_requests"], 0)
        self.assertEqual(mine["workbot_runs"], 1)
        self.assertEqual(mine["after_service"], counts["after_service"]["count"])
        self.assertEqual(member["attendance"], (await self.get("/summary")).json()["attendance"])

    async def test_outsider_is_forbidden(self):
        outsider = await sync_to_async(User.objects.create_user)(
            email="outsider@example.com",
            password="password1234!",
            status=User.UserStatusChoice.ACTIVE,
        )
        response = await self.get("/summary", outsider)
        self.assertEqual(response.status_code, 403)


class ActivityTests(DashboardTestCase):
    async def test_lists_workspace_activity_newest_first_with_limit(self):
        tasks = await sync_to_async(self.db)("tasks")
        for title in ("첫 업무", "둘째 업무", "셋째 업무"):
            await sync_to_async(create_record)(
                self.member, tasks.id, {"title": title}, RecordActivity.Source.USER
            )
        other = await Workspace.objects.acreate(name="다른 회사", slug="other")
        other_db = await Database.objects.acreate(workspace=other, name="업무", slug="tasks")
        other_record = await Record.objects.acreate(database=other_db, title="남의 업무")
        await RecordActivity.objects.acreate(
            record=other_record, actor=self.owner, action=RecordActivity.Action.CREATED
        )

        response = await self.get("/activity?limit=2", self.member, now=None)
        self.assertEqual(response.status_code, 200, response.json())
        rows = response.json()
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0]["record_title"], "셋째 업무")
        self.assertEqual(rows[1]["record_title"], "둘째 업무")
        self.assertEqual(rows[0]["actor_name"], "이멤버")
        self.assertEqual(rows[0]["database_slug"], "tasks")
        self.assertEqual(rows[0]["action"], "created")
        self.assertNotIn("changes", rows[0])

        everything = (await self.get("/activity?limit=50", now=None)).json()
        self.assertNotIn("남의 업무", [row["record_title"] for row in everything])
        self.assertEqual((await self.get("/activity?limit=51", now=None)).status_code, 422)


class LeaveTests(DashboardTestCase):
    async def test_manager_gets_everyone_and_member_only_self(self):
        with patch("leave.service.timezone.now", return_value=NOW):
            manager = await self.get("/leave")
            member = await self.get("/leave", self.member)
        self.assertEqual(manager.status_code, 200, manager.json())
        data = manager.json()
        self.assertTrue(data["is_manager"])
        titles = {row["employee_title"] for row in data["employees"]}
        self.assertTrue({"김대표", "이멤버"} <= titles)
        self.assertEqual(data["mine"]["employee_title"], "김대표")
        self.assertAlmostEqual(
            data["totals"]["total_days"], sum(row["total_days"] for row in data["employees"])
        )
        for row in data["low_remaining"]:
            self.assertLess(row["remaining_days"], 3)

        mine = member.json()
        self.assertFalse(mine["is_manager"])
        self.assertEqual(mine["mine"]["employee_title"], "이멤버")
        self.assertEqual(mine["employees"], [])
        self.assertIsNone(mine["totals"])

    async def test_member_without_employee_record_gets_null(self):
        stranger = await sync_to_async(User.objects.create_user)(
            email="new@example.com",
            password="password1234!",
            status=User.UserStatusChoice.ACTIVE,
            name="신입없음",
        )
        await WorkspaceMember.objects.acreate(
            workspace=self.workspace, user=stranger, role=WorkspaceMember.Role.MEMBER
        )
        response = await self.get("/leave", stranger)
        self.assertEqual(response.status_code, 200, response.json())
        self.assertIsNone(response.json()["mine"])


class MailTests(DashboardTestCase):
    def setUp(self):
        super().setUp()
        self.owner_account = UserMailAccount.objects.create(
            user=self.owner, username="ceo", password_encrypted=encrypt_secret("x"), is_verified=True
        )
        self.member_account = UserMailAccount.objects.create(
            user=self.member, username="member", password_encrypted=encrypt_secret("x"), is_verified=True
        )
        now = timezone.now()
        self._mail(self.owner_account, "1", "오늘 마감 견적", "urgent", now - timedelta(hours=1))
        self._mail(self.member_account, "1", "서버 장애", "urgent", now - timedelta(hours=2))
        self._mail(self.member_account, "2", "회의록 공유", "normal", now - timedelta(hours=3))
        self._mail(self.member_account, "3", "지난주 클레임", "urgent", now - timedelta(days=10))

    def _mail(self, account, uid: str, subject: str, importance: str, sent_at) -> MailMessage:
        return MailMessage.objects.create(
            account=account,
            uid=uid,
            subject=subject,
            sender="client@example.com",
            snippet=f"{subject} 본문",
            importance=importance,
            sent_at=sent_at,
        )

    def _llm(self) -> dict[str, Any]:
        return {
            "overall": "견적 마감과 서버 장애를 오늘 챙겨야 합니다.",
            "members": [
                {"user_id": self.owner.id, "summary": "견적 마감 메일이 있습니다."},
                {"user_id": self.member.id, "summary": "서버 장애 신고가 들어왔습니다."},
                {"user_id": 999999, "summary": "모르는 사람"},
            ],
        }

    async def test_member_is_forbidden(self):
        with patch("assistant.llm.complete_json") as called:
            response = await self.get("/mail", self.member, now=None)
        self.assertEqual(response.status_code, 403)
        called.assert_not_called()

    async def test_summary_counts_and_recent_urgent_list(self):
        with patch("assistant.llm.complete_json", return_value=self._llm()) as called:
            response = await self.get("/mail", now=None)
        self.assertEqual(response.status_code, 200, response.json())
        called.assert_called_once()
        data = response.json()
        self.assertEqual(data["overall_summary"], "견적 마감과 서버 장애를 오늘 챙겨야 합니다.")
        self.assertFalse(data["summary_stale"])
        members = {row["user_id"]: row for row in data["members"]}
        self.assertEqual(members[self.member.id]["summary"], "서버 장애 신고가 들어왔습니다.")
        self.assertEqual(members[self.owner.id]["latest_subject"], "오늘 마감 견적")
        self.assertEqual(len(members), 2)
        self.assertEqual(
            [row["subject"] for row in data["urgent"]],
            ["오늘 마감 견적", "서버 장애"],
        )
        self.assertEqual(data["urgent"][1]["user_name"], "이멤버")
        digest = await MailDigest.objects.aget(workspace=self.workspace)
        self.assertEqual([item["user_id"] for item in digest.summary["members"]], [self.owner.id, self.member.id])

    async def test_cached_summary_is_reused_until_new_mail_or_refresh(self):
        with patch("assistant.llm.complete_json", return_value=self._llm()) as called:
            await self.get("/mail", now=None)
            await self.get("/mail", now=None)
            self.assertEqual(called.call_count, 1)
            await sync_to_async(self._mail)(
                self.owner_account, "9", "새 메일", "normal", timezone.now()
            )
            await self.get("/mail", now=None)
            self.assertEqual(called.call_count, 2)
            await self.get("/mail?refresh=true", now=None)
            self.assertEqual(called.call_count, 3)

    async def test_failed_summary_returns_previous_one_as_stale(self):
        with patch("assistant.llm.complete_json", side_effect=HttpError(502, "언어 모델 호출에 실패했습니다.")):
            first = (await self.get("/mail", now=None)).json()
        self.assertIsNone(first["overall_summary"])
        self.assertTrue(first["summary_stale"])
        self.assertEqual(len(first["urgent"]), 2)

        with patch("assistant.llm.complete_json", return_value=self._llm()):
            await self.get("/mail", now=None)
        with patch("assistant.llm.complete_json", side_effect=HttpError(502, "실패")):
            stale = (await self.get("/mail?refresh=true", now=None)).json()
        self.assertTrue(stale["summary_stale"])
        self.assertEqual(stale["overall_summary"], "견적 마감과 서버 장애를 오늘 챙겨야 합니다.")
