from datetime import date, datetime
from unittest.mock import patch

from asgiref.sync import sync_to_async
from django.conf import settings
from django.contrib.auth import get_user_model
from django.test import TestCase
from ninja.errors import HttpError
from ninja.testing import TestAsyncClient

from approval.service import request_trip
from attendance.api import router
from user.utils import get_access_token
from workspace.models import Database, Property, Record, RecordActivity, Workspace, WorkspaceMember
from workspace.pages import seed_koc_pages
from workspace.utils import (
    MCP_CLIENT_HEADER,
    create_record,
    duplicate_record,
    export_values,
    update_record,
)

User = get_user_model()
USER = RecordActivity.Source.USER
MCP = RecordActivity.Source.MCP

MORNING = datetime(2026, 12, 21, 9, 0, 0)
BACK = datetime(2026, 12, 21, 15, 30, 0)
EVENING = datetime(2026, 12, 21, 18, 0, 0)
TODAY = date(2026, 12, 21)


class TripReturnFixture(TestCase):
    def setUp(self):
        self.client = TestAsyncClient(router)
        self.owner = self._user("ceo@example.com", "김대표")
        self.member = self._user("member@example.com", "이멤버")
        seed_koc_pages()
        self.workspace = Workspace.objects.get(slug="koc")
        self.admin = self._user("admin@example.com", "최관리")
        WorkspaceMember.objects.create(
            workspace=self.workspace, user=self.admin, role=WorkspaceMember.Role.ADMIN
        )
        employees = self.db("employees")
        for user in (self.owner, self.member, self.admin):
            create_record(
                self.owner,
                employees.id,
                {"title": user.name, "values": {"email": user.email, "employment_status": "재직"}},
                USER,
            )

    def _user(self, email: str, name: str):
        return User.objects.create_user(
            email=email,
            password="password1234!",
            status=User.UserStatusChoice.ACTIVE,
            name=name,
        )

    def db(self, slug: str) -> Database:
        return Database.objects.get(workspace=self.workspace, slug=slug)

    def headers(self, user, *, mcp: bool = False) -> dict[str, str]:
        token, _expires = get_access_token({"user_id": user.id, "env": settings.DJANGO_ENV_NAME})
        headers = {"Authorization": f"Bearer {token}"}
        if mcp:
            headers[MCP_CLIENT_HEADER] = MCP
        return headers

    def _trip(self, start: date, end: date | None = None, *, status: str = "승인") -> int:
        item = request_trip(
            self.member,
            self.workspace.id,
            destination="부산",
            purpose="협력사 방문",
            start_date=start,
            end_date=end,
            estimated_cost=None,
            source=USER,
        )
        if status != "대기":
            update_record(self.owner, item["record_id"], {"values": {"approval_status": status}}, USER)
        return int(item["record_id"])

    def _trip_values(self, record_id: int) -> dict:
        return export_values(Record.objects.get(id=record_id))

    def _drop_return_column(self) -> None:
        """시드를 다시 돌리지 않은 기존 워크스페이스처럼 출장 표에서 복귀시각 칸을 없앱니다."""
        for prop in Property.all_objects.filter(database=self.db("trip"), slug="returned_at"):
            prop.hard_delete()

    def _return_column(self) -> Property | None:
        return Property.objects.filter(database=self.db("trip"), slug="returned_at").first()

    async def _post(self, path: str, at: datetime, *, mcp: bool = False):
        with patch("attendance.service.timezone.now", return_value=at):
            return await self.client.post(
                path,
                json={"workspace_id": self.workspace.id},
                headers=self.headers(self.member, mcp=mcp),
            )

    async def _today(self, at: datetime):
        with patch("attendance.service.timezone.now", return_value=at):
            return await self.client.get(
                f"/today?workspace_id={self.workspace.id}",
                headers=self.headers(self.member),
            )


class TripReturnApiTests(TripReturnFixture):
    async def test_trip_return_stamps_the_trip_and_keeps_working(self):
        trip_id = await sync_to_async(self._trip)(TODAY)

        before = await self._today(MORNING)
        self.assertEqual(before.status_code, 200, before.json())
        self.assertEqual(
            before.json()["trip"],
            {
                "record_id": trip_id,
                "title": "2026.12.21 이멤버 부산",
                "destination": "부산",
                "start_date": "2026-12-21",
                "end_date": "2026-12-21",
                "approval_status": "승인",
                "returned_at": None,
            },
        )

        clocked = await self._post("/clock-in", MORNING)
        self.assertEqual(clocked.status_code, 200, clocked.json())
        self.assertEqual(clocked.json()["trip"]["record_id"], trip_id)

        back = await self._post("/trip-return", BACK)
        self.assertEqual(back.status_code, 200, back.json())
        body = back.json()
        self.assertEqual(body["state"], "in")
        self.assertEqual(body["check_in"], "2026-12-21T09:00:00")
        self.assertIsNone(body["check_out"])
        self.assertEqual(body["trip"]["record_id"], trip_id)
        self.assertEqual(body["trip"]["returned_at"], "2026-12-21T15:30:00")
        values = await sync_to_async(self._trip_values)(trip_id)
        self.assertTrue(str(values["returned_at"]).startswith("2026-12-21T15:30:00"))
        self.assertEqual(values["approval_status"], "승인")

        again = await self._post("/trip-return", EVENING)
        self.assertEqual(again.status_code, 409)
        self.assertEqual(again.json()["detail"], "출장 복귀는 이미 기록했습니다.")

        out = await self._post("/clock-out", EVENING)
        self.assertEqual(out.status_code, 200, out.json())
        self.assertEqual(out.json()["state"], "out")
        self.assertEqual(out.json()["trip"]["returned_at"], "2026-12-21T15:30:00")

    async def test_trip_return_needs_clock_in_and_no_clock_out(self):
        await sync_to_async(self._trip)(TODAY)

        early = await self._post("/trip-return", MORNING)
        self.assertEqual(early.status_code, 400)
        self.assertEqual(early.json()["detail"], "출근 기록이 없습니다.")

        await self._post("/clock-in", MORNING)
        await self._post("/clock-out", BACK)
        late = await self._post("/trip-return", EVENING)
        self.assertEqual(late.status_code, 409)
        self.assertEqual(late.json()["detail"], "오늘 퇴근은 이미 있습니다.")

    async def test_trip_return_needs_a_trip_today_that_is_not_rejected(self):
        await sync_to_async(self._trip)(date(2026, 12, 18), date(2026, 12, 19))
        await sync_to_async(self._trip)(TODAY, status="반려")
        await self._post("/clock-in", MORNING)

        today = await self._today(BACK)
        self.assertIsNone(today.json()["trip"])
        response = await self._post("/trip-return", BACK)
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json()["detail"], "오늘 진행 중인 출장 신청이 없습니다.")

    async def test_waiting_multi_day_trip_returns_early_through_mcp(self):
        trip_id = await sync_to_async(self._trip)(date(2026, 12, 20), date(2026, 12, 23), status="대기")
        await self._post("/clock-in", MORNING)

        back = await self._post("/trip-return", BACK, mcp=True)
        self.assertEqual(back.status_code, 200, back.json())
        trip = back.json()["trip"]
        self.assertEqual(trip["record_id"], trip_id)
        self.assertEqual(trip["start_date"], "2026-12-20")
        self.assertEqual(trip["end_date"], "2026-12-23")
        self.assertEqual(trip["approval_status"], "대기")
        self.assertEqual(trip["returned_at"], "2026-12-21T15:30:00")
        record = await sync_to_async(Record.objects.get)(id=trip_id)
        last = await sync_to_async(lambda: record.activities.order_by("-id").first())()
        self.assertEqual(last.source, MCP)
        values = await sync_to_async(self._trip_values)(trip_id)
        self.assertEqual(values["approval_status"], "대기")


class TripReturnColumnTests(TripReturnFixture):
    """시드 명령 없이 배포한 워크스페이스에도 복귀시각 칸이 생기는지 봅니다."""

    async def test_trip_return_adds_the_column_when_the_trip_table_has_none(self):
        trip_id = await sync_to_async(self._trip)(TODAY)
        await sync_to_async(self._drop_return_column)()

        today = await self._today(MORNING)
        self.assertEqual(today.status_code, 200, today.json())
        self.assertEqual(today.json()["trip"]["record_id"], trip_id)
        self.assertIsNone(today.json()["trip"]["returned_at"])
        self.assertIsNone(await sync_to_async(self._return_column)())

        await self._post("/clock-in", MORNING)
        back = await self._post("/trip-return", BACK)

        self.assertEqual(back.status_code, 200, back.json())
        self.assertEqual(back.json()["trip"]["returned_at"], "2026-12-21T15:30:00")
        column = await sync_to_async(self._return_column)()
        self.assertIsNotNone(column)
        self.assertEqual(column.name, "복귀시각")
        self.assertEqual(column.type, Property.Type.DATE)
        values = await sync_to_async(self._trip_values)(trip_id)
        self.assertTrue(str(values["returned_at"]).startswith("2026-12-21T15:30:00"))

    def test_first_trip_save_adds_the_column(self):
        self._drop_return_column()
        self.assertIsNone(self._return_column())

        self._trip(TODAY, status="대기")

        self.assertIsNotNone(self._return_column())


class TripReturnGuardTests(TripReturnFixture):
    def test_returned_at_is_not_written_directly_except_by_a_manager_on_screen(self):
        trip_id = self._trip(TODAY, status="대기")

        with self.assertRaises(HttpError) as member:
            update_record(self.member, trip_id, {"values": {"returned_at": "2026-12-21T15:00:00"}}, USER)
        self.assertEqual(member.exception.status_code, 403)
        with self.assertRaises(HttpError) as admin_mcp:
            update_record(self.admin, trip_id, {"values": {"returned_at": "2026-12-21T15:00:00"}}, MCP)
        self.assertEqual(admin_mcp.exception.status_code, 403)
        self.assertIsNone(self._trip_values(trip_id).get("returned_at"))

        update_record(self.owner, trip_id, {"values": {"returned_at": "2026-12-21T16:00:00"}}, USER)
        self.assertTrue(str(self._trip_values(trip_id)["returned_at"]).startswith("2026-12-21T16:00:00"))

        update_record(
            self.member,
            trip_id,
            {"values": {"purpose": "협력사 미팅", "returned_at": "2026-12-21T16:00:00"}},
            USER,
        )
        self.assertEqual(self._trip_values(trip_id)["purpose"], "협력사 미팅")

    def test_duplicated_trip_starts_without_a_return_time(self):
        trip_id = self._trip(TODAY, status="대기")
        update_record(self.owner, trip_id, {"values": {"returned_at": "2026-12-21T16:00:00"}}, USER)

        copy = duplicate_record(self.member, trip_id, USER)

        self.assertFalse(self._trip_values(copy["id"]).get("returned_at"))
