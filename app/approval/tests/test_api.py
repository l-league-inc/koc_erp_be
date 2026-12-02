from datetime import date

from asgiref.sync import sync_to_async
from django.conf import settings
from django.contrib.auth import get_user_model
from django.test import TestCase
from ninja.errors import HttpError
from ninja.testing import TestAsyncClient

from approval.api import router
from user.utils import get_access_token
from workspace.models import Database, Record, RecordActivity, Workspace, WorkspaceMember
from workspace.pages import seed_koc_pages
from workspace.utils import MCP_CLIENT_HEADER, create_record, export_values, update_record

User = get_user_model()
USER = RecordActivity.Source.USER
MCP = RecordActivity.Source.MCP


class ApprovalFixture(TestCase):
    def setUp(self):
        self.client = TestAsyncClient(router)
        self.owner = self._user("ceo@example.com", "김대표")
        self.member = self._user("member@example.com", "이멤버")
        self.other = self._user("other@example.com", "박동료")
        seed_koc_pages()
        self.workspace = Workspace.objects.get(slug="koc")
        self.admin = self._user("admin@example.com", "최관리")
        WorkspaceMember.objects.create(
            workspace=self.workspace, user=self.admin, role=WorkspaceMember.Role.ADMIN
        )
        employees = self.db("employees")
        for user in (self.owner, self.member, self.other, self.admin):
            create_record(
                self.owner,
                employees.id,
                {"title": user.name, "values": {"email": user.email, "employment_status": "재직"}},
                USER,
            )

    # 준비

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

    def _expense(self, user) -> int:
        saved = create_record(
            user,
            self.db("expense_request").id,
            {"title": "택시비", "values": {"amount": 15000}},
            MCP,
        )
        return saved["id"]

    async def _post(self, path: str, user, body: dict, *, mcp: bool = True):
        return await self.client.post(path, json=body, headers=self.headers(user, mcp=mcp))


class ApprovalApiTests(ApprovalFixture):
    # 신청

    async def test_trip_request_is_own_and_waiting(self):
        response = await self._post(
            "/trip",
            self.member,
            {
                "workspace_id": self.workspace.id,
                "destination": "부산",
                "purpose": "협력사 방문",
                "start_date": "2026-12-10",
                "end_date": "2026-12-11",
                "estimated_cost": 200000,
            },
        )
        self.assertEqual(response.status_code, 201, response.json())
        item = response.json()
        self.assertEqual(item["kind"], "trip")
        self.assertEqual(item["employee"]["title"], "이멤버")
        record = await sync_to_async(Record.objects.get)(id=item["record_id"])
        values = await sync_to_async(export_values)(record)
        self.assertEqual(values["approval_status"], "대기")
        self.assertTrue(values["period"]["start"].startswith("2026-12-10"))
        self.assertTrue(values["period"]["end"].startswith("2026-12-11"))

        again = await self._post(
            "/trip",
            self.member,
            {"workspace_id": self.workspace.id, "destination": "부산", "start_date": "2026-12-10"},
        )
        self.assertEqual(again.status_code, 409)

    async def test_trip_request_rejects_bad_period(self):
        response = await self._post(
            "/trip",
            self.member,
            {
                "workspace_id": self.workspace.id,
                "destination": "부산",
                "start_date": "2026-12-10",
                "end_date": "2026-12-09",
            },
        )
        self.assertEqual(response.status_code, 400)

    async def test_expense_and_purchase_requests(self):
        expense = await self._post(
            "/expense",
            self.member,
            {
                "workspace_id": self.workspace.id,
                "amount": 12000,
                "spent_on": "2026-12-01",
                "category": "교통비",
                "reason": "고객사 방문",
            },
        )
        self.assertEqual(expense.status_code, 201, expense.json())
        self.assertEqual(expense.json()["values"]["amount"], "12000")
        purchase = await self._post(
            "/purchase",
            self.member,
            {"workspace_id": self.workspace.id, "title": "모니터", "quantity": 2, "item_id": 999999},
        )
        self.assertEqual(purchase.status_code, 400)
        purchase = await self._post(
            "/purchase",
            self.member,
            {"workspace_id": self.workspace.id, "title": "모니터", "quantity": 2},
        )
        self.assertEqual(purchase.status_code, 201, purchase.json())
        self.assertEqual(purchase.json()["employee"]["title"], "이멤버")

    def test_member_cannot_file_a_trip_for_someone_else(self):
        other_row = Record.objects.get(database=self.db("employees"), title="박동료")
        with self.assertRaises(HttpError) as caught:
            create_record(
                self.member,
                self.db("trip").id,
                {"title": "대리 출장", "values": {"applicant": [other_row.id]}},
                USER,
            )
        self.assertEqual(caught.exception.status_code, 403)

    # 대기 목록

    async def test_pending_is_scoped_for_members(self):
        mine = await sync_to_async(self._expense)(self.member)
        theirs = await sync_to_async(self._expense)(self.other)

        member_view = await self.client.get(
            f"/pending?workspace_id={self.workspace.id}", headers=self.headers(self.member, mcp=True)
        )
        self.assertEqual(member_view.status_code, 200)
        self.assertFalse(member_view.json()["is_manager"])
        ids = {item["record_id"] for item in member_view.json()["items"]}
        self.assertIn(mine, ids)
        self.assertNotIn(theirs, ids)

        admin_view = await self.client.get(
            f"/pending?workspace_id={self.workspace.id}", headers=self.headers(self.admin, mcp=True)
        )
        self.assertTrue(admin_view.json()["is_manager"])
        ids = {item["record_id"] for item in admin_view.json()["items"]}
        self.assertTrue({mine, theirs} <= ids)

    # 결정

    async def test_member_cannot_decide(self):
        record_id = await sync_to_async(self._expense)(self.other)
        response = await self._post(
            "/decide",
            self.member,
            {"workspace_id": self.workspace.id, "kind": "expense", "record_id": record_id, "decision": "승인"},
        )
        self.assertEqual(response.status_code, 403)

    async def test_manager_decides_through_mcp_and_activity_says_mcp(self):
        record_id = await sync_to_async(self._expense)(self.member)
        response = await self._post(
            "/decide",
            self.admin,
            {"workspace_id": self.workspace.id, "kind": "expense", "record_id": record_id, "decision": "승인"},
        )
        self.assertEqual(response.status_code, 200, response.json())
        self.assertEqual(response.json()["status"], "승인")
        record = await sync_to_async(Record.objects.get)(id=record_id)
        values = await sync_to_async(export_values)(record)
        self.assertEqual([card["title"] for card in values["approver"]], ["최관리"])
        last = await sync_to_async(lambda: record.activities.order_by("-id").first())()
        self.assertEqual(last.source, MCP)

        again = await self._post(
            "/decide",
            self.admin,
            {"workspace_id": self.workspace.id, "kind": "expense", "record_id": record_id, "decision": "반려"},
        )
        self.assertEqual(again.status_code, 409)

    async def test_manager_decides_trip(self):
        created = await self._post(
            "/trip",
            self.member,
            {"workspace_id": self.workspace.id, "destination": "대전", "start_date": "2026-12-15"},
        )
        record_id = created.json()["record_id"]
        response = await self._post(
            "/decide",
            self.owner,
            {"workspace_id": self.workspace.id, "kind": "trip", "record_id": record_id, "decision": "반려"},
        )
        self.assertEqual(response.status_code, 200, response.json())
        self.assertEqual(response.json()["status"], "반려")

    def test_mcp_record_update_still_cannot_approve(self):
        record_id = self._expense(self.member)
        with self.assertRaises(HttpError) as caught:
            update_record(self.admin, record_id, {"values": {"approval_status": "승인"}}, MCP)
        self.assertEqual(caught.exception.status_code, 403)
        self.assertEqual(export_values(Record.objects.get(id=record_id))["approval_status"], "대기")

    async def test_kind_must_match_database(self):
        record_id = await sync_to_async(self._expense)(self.member)
        response = await self._post(
            "/decide",
            self.admin,
            {"workspace_id": self.workspace.id, "kind": "purchase", "record_id": record_id, "decision": "승인"},
        )
        self.assertEqual(response.status_code, 404)


class LeaveDecisionTests(ApprovalFixture):
    """휴가와 야근도 같은 결정 도구로 처리합니다."""

    def setUp(self):
        super().setUp()
        employees = self.db("employees")
        for row in Record.objects.filter(database=employees):
            update_record(self.owner, row.id, {"values": {"hired_on": "2020-01-01"}}, USER)

    def _leave(self, user, source: str) -> int:
        from leave.service import request_leave

        saved = request_leave(user, self.workspace.id, "연차", date(2026, 12, 21), None, "", source)
        return int(saved["leave"]["record_id"])

    def test_mcp_leave_request_by_admin_stays_waiting_and_mcp_decision_works(self):
        from approval.service import decide

        record_id = self._leave(self.admin, MCP)
        values = export_values(Record.objects.get(id=record_id))
        self.assertEqual(values["approval_status"], "대기")
        result = decide(self.owner, self.workspace.id, "leave", record_id, "승인", MCP)
        self.assertEqual(result["status"], "승인")
        with self.assertRaises(HttpError) as caught:
            decide(self.member, self.workspace.id, "leave", record_id, "반려", MCP)
        self.assertEqual(caught.exception.status_code, 403)
