from asgiref.sync import sync_to_async
from django.conf import settings
from django.contrib.auth import authenticate, get_user_model
from django.test import TestCase
from django.utils import timezone
from ninja.errors import HttpError
from ninja.testing import TestAsyncClient

from api.security import get_user_from_access_token
from attendance.guard import _self_employee_id
from employee.api import router
from user.models import Jwt
from user.utils import get_access_token
from workspace.models import Database, Property, Record, RecordActivity, Workspace, WorkspaceMember
from workspace.pages import seed_koc_pages
from workspace.seed import seed_koc_workspace
from workspace.utils import (
    create_record,
    delete_record,
    duplicate_record,
    export_values,
    update_record,
)

User = get_user_model()
SOURCE = RecordActivity.Source.USER


class EmployeesFixture(TestCase):
    def setUp(self):
        self.client = TestAsyncClient(router)
        self.owner = self._user("owner@example.com", "대표")
        seed_koc_workspace()
        self.workspace = Workspace.objects.get(slug="koc")
        self.admin = self._user("admin@example.com", "관리자", WorkspaceMember.Role.ADMIN)
        self.member = self._user("member@example.com", "이멤버", WorkspaceMember.Role.MEMBER)
        self.worker = self._user("worker@example.com", "김근무", WorkspaceMember.Role.MEMBER)
        Jwt.objects.create(user=self.worker, access="a", refresh="r")
        self.employees = self._employees()
        self.row = self._person("김근무", "worker@example.com")

    # 준비

    def _user(self, email: str, name: str, role: str | None = None):
        user = User.objects.create_user(
            email=email,
            password="password1234!",
            status=User.UserStatusChoice.ACTIVE,
            name=name,
            is_employee=True,
        )
        if role is not None:
            WorkspaceMember.objects.create(workspace=self.workspace, user=user, role=role)
        return user

    def _employees(self) -> Database:
        employees = Database.objects.create(
            workspace=self.workspace, name="임직원", slug="employees"
        )
        Property.objects.create(database=employees, name="이름", slug="title", type=Property.Type.TITLE)
        Property.objects.create(
            database=employees, name="사내 이메일", slug="email", type=Property.Type.EMAIL
        )
        Property.objects.create(database=employees, name="퇴사일", slug="left_on", type=Property.Type.DATE)
        # 운영 DB처럼 선택지가 재직 하나뿐인 상태에서 시작합니다.
        Property.objects.create(
            database=employees,
            name="재직상태",
            slug="employment_status",
            type=Property.Type.STATUS,
            config={"options": [{"id": "o_1", "name": "재직", "color": "green"}]},
        )
        return employees

    def _person(self, title: str, email: str = "", status: str = "재직") -> Record:
        values = {"employment_status": status}
        if email:
            values["email"] = email
        saved = create_record(
            self.admin, self.employees.id, {"title": title, "values": values}, SOURCE
        )
        return Record.objects.get(id=saved["id"])

    def _set(self, user, record: Record, **values):
        return update_record(user, record.id, {"values": values}, SOURCE)

    def headers(self, user):
        token, _expires = get_access_token({"user_id": user.id, "env": settings.DJANGO_ENV_NAME})
        return {"Authorization": f"Bearer {token}"}


class EmploymentTests(EmployeesFixture):
    # 표에서 바꾸기

    def test_status_options_are_added_to_an_existing_database(self):
        self._set(self.admin, self.row, employment_status="휴직")
        prop = self.employees.properties.get(slug="employment_status")
        names = [option["name"] for option in prop.config["options"]]
        self.assertEqual(names, ["재직", "휴직", "퇴사"])

    def test_resign_in_table_blocks_login_and_fills_left_on(self):
        self._set(self.admin, self.row, employment_status="퇴사")

        self.worker.refresh_from_db()
        self.assertFalse(self.worker.is_active)
        self.assertFalse(self.worker.is_employee)
        self.assertEqual(self.worker.status, User.UserStatusChoice.SUSPENDED)
        self.assertFalse(Jwt.objects.filter(user=self.worker).exists())
        self.assertIsNone(authenticate(email="worker@example.com", password="password1234!"))
        values = export_values(self.row)
        self.assertTrue(values["left_on"].startswith(timezone.now().date().isoformat()))

    def test_reinstate_in_table_restores_login_and_clears_left_on(self):
        self._set(self.admin, self.row, employment_status="퇴사")
        self._set(self.admin, self.row, employment_status="재직")

        self.worker.refresh_from_db()
        self.assertTrue(self.worker.is_active)
        self.assertTrue(self.worker.is_employee)
        self.assertEqual(self.worker.status, User.UserStatusChoice.ACTIVE)
        self.assertIsNone(export_values(self.row).get("left_on"))
        self.assertIsNotNone(authenticate(email="worker@example.com", password="password1234!"))

    def test_leave_keeps_login_and_clock_in_lookup(self):
        self._set(self.admin, self.row, employment_status="휴직")

        self.worker.refresh_from_db()
        self.assertTrue(self.worker.is_active)
        self.assertEqual(_self_employee_id(self.worker, self.workspace.id), self.row.id)

    def test_member_cannot_resign_or_reinstate(self):
        with self.assertRaises(HttpError) as caught:
            self._set(self.member, self.row, employment_status="퇴사")
        self.assertEqual(caught.exception.status_code, 403)

        self._set(self.admin, self.row, employment_status="퇴사")
        with self.assertRaises(HttpError) as caught:
            self._set(self.member, self.row, employment_status="재직")
        self.assertEqual(caught.exception.status_code, 403)

    def test_self_and_owner_cannot_be_resigned(self):
        own = self._person("관리자", "admin@example.com")
        with self.assertRaises(HttpError) as caught:
            self._set(self.admin, own, employment_status="퇴사")
        self.assertEqual(caught.exception.status_code, 400)

        boss = self._person("대표", "owner@example.com")
        with self.assertRaises(HttpError) as caught:
            self._set(self.admin, boss, employment_status="퇴사")
        self.assertEqual(caught.exception.status_code, 400)
        self.owner.refresh_from_db()
        self.assertTrue(self.owner.is_active)

    def test_creating_a_resigned_row_requires_a_manager(self):
        with self.assertRaises(HttpError) as caught:
            create_record(
                self.member,
                self.employees.id,
                {"title": "퇴사자", "values": {"employment_status": "퇴사"}},
                SOURCE,
            )
        self.assertEqual(caught.exception.status_code, 403)

    def test_duplicating_a_resigned_row_requires_a_manager(self):
        self._set(self.admin, self.row, employment_status="퇴사")
        with self.assertRaises(HttpError):
            duplicate_record(self.member, self.row.id, SOURCE)

    def test_resigned_namesake_does_not_block_clock_in(self):
        self.worker.email = "worker-new@example.com"
        self.worker.save(update_fields=["email"])
        self._set(self.admin, self.row, employment_status="퇴사")
        current = self._person("김근무")

        self.assertEqual(_self_employee_id(self.worker, self.workspace.id), current.id)

    # 토큰

    async def test_access_token_stops_working_after_resign(self):
        token, _expires = get_access_token(
            {"user_id": self.worker.id, "env": settings.DJANGO_ENV_NAME}
        )
        self.assertIsNotNone(await get_user_from_access_token(token))

        await sync_to_async(self._set)(self.admin, self.row, employment_status="퇴사")

        self.assertIsNone(await get_user_from_access_token(token))

    # 전용 API

    async def test_resign_api_saves_left_on_and_reports_account(self):
        response = await self.client.post(
            "/resign",
            json={"workspace_id": self.workspace.id, "record_id": self.row.id, "left_on": "2026-11-30"},
            headers=self.headers(self.admin),
        )
        self.assertEqual(response.status_code, 200, response.json())
        body = response.json()
        self.assertEqual(body["employment_status"], "퇴사")
        self.assertEqual(body["left_on"], "2026-11-30")
        self.assertEqual(body["account"]["user_id"], self.worker.id)
        self.assertFalse(body["account"]["is_active"])

        again = await self.client.post(
            "/resign",
            json={"workspace_id": self.workspace.id, "record_id": self.row.id},
            headers=self.headers(self.admin),
        )
        self.assertEqual(again.status_code, 409)

    async def test_reinstate_api_can_return_to_leave(self):
        await sync_to_async(self._set)(self.admin, self.row, employment_status="퇴사")
        response = await self.client.post(
            "/reinstate",
            json={"workspace_id": self.workspace.id, "record_id": self.row.id, "status": "휴직"},
            headers=self.headers(self.admin),
        )
        self.assertEqual(response.status_code, 200, response.json())
        body = response.json()
        self.assertEqual(body["employment_status"], "휴직")
        self.assertIsNone(body["left_on"])
        self.assertTrue(body["account"]["is_active"])

        again = await self.client.post(
            "/reinstate",
            json={"workspace_id": self.workspace.id, "record_id": self.row.id},
            headers=self.headers(self.admin),
        )
        self.assertEqual(again.status_code, 409)

    async def test_resign_api_rejects_members_and_other_databases(self):
        response = await self.client.post(
            "/resign",
            json={"workspace_id": self.workspace.id, "record_id": self.row.id},
            headers=self.headers(self.member),
        )
        self.assertEqual(response.status_code, 403)

        other = await sync_to_async(Database.objects.create)(
            workspace=self.workspace, name="기타", slug="others"
        )
        await sync_to_async(Property.objects.create)(
            database=other, name="이름", slug="title", type=Property.Type.TITLE
        )
        row = await sync_to_async(create_record)(
            self.admin, other.id, {"title": "아무개"}, SOURCE
        )
        response = await self.client.post(
            "/resign",
            json={"workspace_id": self.workspace.id, "record_id": row["id"]},
            headers=self.headers(self.admin),
        )
        self.assertEqual(response.status_code, 404)

    async def test_employment_api_without_account(self):
        row = await sync_to_async(self._person)("이메일없음")
        response = await self.client.get(
            f"/{row.id}/employment?workspace_id={self.workspace.id}",
            headers=self.headers(self.member),
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["employment_status"], "재직")
        self.assertIsNone(response.json()["account"])


class EmploymentSeedTests(TestCase):
    def test_seed_adds_leave_and_resigned_options(self):
        User.objects.create_user(
            email="owner@example.com", password="password1234!", status=User.UserStatusChoice.ACTIVE
        )
        seed_koc_pages()
        prop = Property.objects.get(database__slug="employees", slug="employment_status")
        names = [option["name"] for option in prop.config["options"]]
        self.assertEqual(names, ["재직", "휴직", "퇴사"])


class EmployeeRecordGuardTests(EmployeesFixture):
    """다른 임직원의 명부 정보는 관리자 화면에서만 바꿀 수 있습니다."""

    def setUp(self):
        super().setUp()
        Property.objects.create(
            database=self.employees, name="연락처", slug="phone", type=Property.Type.PHONE
        )
        Property.objects.create(
            database=self.employees, name="부서", slug="department", type=Property.Type.TEXT
        )
        self.member_row = self._person("이멤버", "member@example.com")

    def _status(self, call) -> int:
        with self.assertRaises(HttpError) as caught:
            call()
        return caught.exception.status_code

    def test_member_cannot_touch_another_employee(self):
        self.assertEqual(self._status(lambda: self._set(self.member, self.row, phone="010-0000-0000")), 403)
        self.assertEqual(
            self._status(lambda: update_record(self.member, self.row.id, {"title": "이멤버"}, SOURCE)),
            403,
        )
        self.assertEqual(self._status(lambda: delete_record(self.member, self.row.id)), 403)

    def test_member_edits_only_own_contact_fields(self):
        self._set(self.member, self.member_row, phone="010-1111-2222")
        self.assertEqual(export_values(self.member_row)["phone"], "010-1111-2222")
        # 바뀌지 않은 값을 함께 보내도 됩니다.
        self._set(self.member, self.member_row, phone="010-3333-4444", email="member@example.com")
        self.assertEqual(
            self._status(lambda: self._set(self.member, self.member_row, email="worker@example.com")),
            403,
        )
        self.assertEqual(
            self._status(lambda: self._set(self.member, self.member_row, department="경영")),
            403,
        )

    def test_member_cannot_create_or_duplicate_employees(self):
        self.assertEqual(
            self._status(
                lambda: create_record(self.member, self.employees.id, {"title": "새사람"}, SOURCE)
            ),
            403,
        )
        self.assertEqual(
            self._status(lambda: duplicate_record(self.member, self.member_row.id, SOURCE)),
            403,
        )

    def test_admin_through_mcp_follows_member_rules(self):
        mcp = RecordActivity.Source.MCP
        self.assertEqual(
            self._status(lambda: update_record(self.admin, self.row.id, {"values": {"phone": "1"}}, mcp)),
            403,
        )
        self._set(self.admin, self.row, phone="010-9999-0000", department="개발")
        self.assertEqual(export_values(self.row)["department"], "개발")

    def test_renaming_does_not_claim_a_linked_employee(self):
        self.member.name = "김근무"
        self.member.email = "member-personal@example.com"
        self.member.save(update_fields=["name", "email"])
        # 김근무 행은 worker 계정 이메일이 적혀 있어 이름으로 가져갈 수 없습니다.
        with self.assertRaises(HttpError):
            _self_employee_id(self.member, self.workspace.id)

    def test_namesake_member_makes_name_match_ambiguous(self):
        unlinked = self._person("박동명", "office@koc.kr")
        self.member.name = "박동명"
        self.member.save(update_fields=["name"])
        self.member.email = "nobody@example.com"
        self.member.save(update_fields=["email"])
        self.assertEqual(_self_employee_id(self.member, self.workspace.id), unlinked.id)
        self._user("other@example.com", "박동명", WorkspaceMember.Role.MEMBER)
        with self.assertRaises(HttpError) as caught:
            _self_employee_id(self.member, self.workspace.id)
        self.assertEqual(caught.exception.message, "임직원 기록이 여러 건입니다.")

    def test_member_cannot_edit_someone_elses_request_body(self):
        from employee.guard import guard_record_body

        leave = Database.objects.create(workspace=self.workspace, name="휴가", slug="leave")
        Property.objects.create(database=leave, name="휴가신청명", slug="title", type=Property.Type.TITLE)
        Property.objects.create(
            database=leave,
            name="임직원",
            slug="employee",
            type=Property.Type.RELATION,
            config={"database_id": self.employees.id},
        )
        theirs = Record.objects.create(database=leave, title="김근무 연차")
        from workspace.utils import apply_values

        apply_values(theirs, {"employee": [self.row.id]})
        mine = Record.objects.create(database=leave, title="이멤버 연차")
        apply_values(mine, {"employee": [self.member_row.id]})

        guard_record_body(self.member, mine, SOURCE)
        self.assertEqual(self._status(lambda: guard_record_body(self.member, theirs, SOURCE)), 403)
        self.assertEqual(
            self._status(lambda: guard_record_body(self.admin, theirs, RecordActivity.Source.MCP)), 403
        )
        guard_record_body(self.admin, theirs, SOURCE)
