import base64
from unittest.mock import patch

from asgiref.sync import sync_to_async
from django.conf import settings
from django.contrib.auth import get_user_model
from django.test import SimpleTestCase, TestCase
from ninja.errors import HttpError
from ninja.testing import TestAsyncClient

from assistant import skillbook
from assistant.agent import _TOOLS, _dispatch
from estimate.compose import draft_from_payload
from estimate.errors import EstimateError
from estimate.schema import EstimateDraft
from estimate.service import document_payload
from estimate.tests.samples import example_payload
from assistant.api import agent_router
from assistant.models import AgentSession, ProposedAction, Skill
from mail.models import RepresentativeMailAccount
from user.utils import get_access_token
from workspace.models import Database, Property, Record, RecordActivity, Workspace
from workspace.seed import seed_koc_workspace
from workspace.utils import create_record, export_values, serialize_record, update_record

User = get_user_model()


def _fake_complete(messages, tools, model=None):
    if any(item.get("role") == "tool" for item in messages):
        return {"content": "출근 초안을 만들었습니다.", "tool_calls": []}
    return {
        "content": "",
        "tool_calls": [
            {
                "id": "call_1",
                "name": "propose_create_record",
                "arguments": {
                    "database_slug": "daily",
                    "title": "출근",
                    "values": {"status": "대기"},
                },
            }
        ],
    }


class AgentApiTests(TestCase):
    def setUp(self):
        self.client = TestAsyncClient(agent_router)
        self.user = User.objects.create_user(
            email="owner@example.com",
            password="password1234!",
            status=User.UserStatusChoice.ACTIVE,
        )
        seed_koc_workspace()
        self.outsider = User.objects.create_user(
            email="outsider@example.com",
            password="password1234!",
            status=User.UserStatusChoice.ACTIVE,
        )

    def headers(self, user=None):
        user = user or self.user
        token, _expires = get_access_token({"user_id": user.id, "env": settings.DJANGO_ENV_NAME})
        return {"Authorization": f"Bearer {token}"}

    def _ensure_database(self, workspace_id: int, slug: str, name: str) -> Database:
        workspace = Workspace.objects.get(id=workspace_id)
        return Database.objects.create(workspace=workspace, name=name, slug=slug)

    def _link_attendance(self, workspace_id: int) -> None:
        employees = self._ensure_database(workspace_id, "employees", "임직원")
        attendance = self._ensure_database(workspace_id, "attendance", "근무 기록")
        Property.objects.create(
            database=attendance,
            name="임직원",
            slug="employee",
            type=Property.Type.RELATION,
            config={"database_id": employees.id},
        )

    def _clock_workspace(self, workspace_id: int) -> tuple[Database, Database]:
        workspace = Workspace.objects.get(id=workspace_id)
        employees = Database.objects.create(workspace=workspace, name="임직원", slug="employees")
        Property.objects.create(
            database=employees, name="이름", slug="title", type=Property.Type.TITLE
        )
        Property.objects.create(
            database=employees, name="사내 이메일", slug="email", type=Property.Type.EMAIL
        )
        attendance = Database.objects.create(workspace=workspace, name="근무 기록", slug="attendance")
        Property.objects.create(
            database=attendance, name="근무기록명", slug="title", type=Property.Type.TITLE
        )
        Property.objects.create(
            database=attendance, name="근무일", slug="work_date", type=Property.Type.DATE
        )
        Property.objects.create(
            database=attendance, name="출근시각", slug="check_in", type=Property.Type.DATE
        )
        Property.objects.create(
            database=attendance,
            name="임직원",
            slug="employee",
            type=Property.Type.RELATION,
            config={"database_id": employees.id},
        )
        return employees, attendance

    async def _workspace_id(self) -> int:
        from workspace.api import router as workspace_router

        client = TestAsyncClient(workspace_router)
        listed = await client.get("/", headers=self.headers())
        return listed.json()[0]["id"]

    async def test_message_proposes_until_confirm(self):
        workspace_id = await self._workspace_id()
        created = await self.client.post(
            "/session",
            json={"workspace_id": workspace_id, "database_slug": "daily"},
            headers=self.headers(),
        )
        self.assertEqual(created.status_code, 201, created.json())
        session_id = created.json()["id"]
        with patch("assistant.agent.llm.complete", _fake_complete):
            message = await self.client.post(
                f"/session/{session_id}/message",
                json={"content": "오늘 출근 등록해줘"},
                headers=self.headers(),
            )
        self.assertEqual(message.status_code, 200, message.json())
        self.assertEqual(message.json()["message"]["content"], "출근 초안을 만들었습니다.")
        action = message.json()["proposed_actions"][0]
        self.assertEqual(action["status"], "pending")
        self.assertEqual(action["payload"]["title"], "출근")
        self.assertEqual(await sync_to_async(Record.objects.filter(title="출근").count)(), 0)

        confirmed = await self.client.post(
            f"/session/{session_id}/confirm",
            json={"action_ids": [action["id"]]},
            headers=self.headers(),
        )
        self.assertEqual(confirmed.status_code, 200, confirmed.json())
        record_id = confirmed.json()["records"][0]["record_id"]
        notice = confirmed.json()["message"]["content"]
        self.assertEqual(notice, f"확정되어 반영되었습니다. 레코드 {record_id} 출근.")
        self.assertEqual(confirmed.json()["message"]["role"], "assistant")
        self.assertIsInstance(confirmed.json()["records"][0]["database_id"], int)
        activity = await sync_to_async(RecordActivity.objects.get)(record_id=record_id)
        self.assertEqual(activity.source, RecordActivity.Source.AGENT)

        listed = await self.client.get("/session", headers=self.headers())
        self.assertEqual(listed.status_code, 200, listed.json())
        self.assertEqual(listed.json()[0]["id"], session_id)
        self.assertEqual(listed.json()[0]["preview"], notice)

        detail = await self.client.get(f"/session/{session_id}", headers=self.headers())
        self.assertEqual(detail.status_code, 200, detail.json())
        self.assertEqual(
            [item["role"] for item in detail.json()["messages"]],
            ["user", "assistant", "assistant"],
        )
        self.assertEqual(detail.json()["messages"][0]["content"], "오늘 출근 등록해줘")
        self.assertEqual(detail.json()["messages"][2]["content"], notice)
        self.assertEqual(detail.json()["proposed_actions"][0]["status"], "confirmed")

        hidden = await self.client.get(
            f"/session/{session_id}",
            headers=self.headers(self.outsider),
        )
        self.assertEqual(hidden.status_code, 404)

    async def test_confirm_normalizes_status_and_drops_unknown(self):
        workspace_id = await self._workspace_id()
        created = await self.client.post(
            "/session",
            json={"workspace_id": workspace_id, "database_slug": "daily"},
            headers=self.headers(),
        )
        self.assertEqual(created.status_code, 201, created.json())
        session_id = created.json()["id"]
        session = await sync_to_async(AgentSession.objects.get)(id=session_id)
        drafted = await sync_to_async(_dispatch)(
            session,
            self.user,
            "propose_create_record",
            {
                "database_slug": "daily",
                "title": "상태 없는 업무",
                "values": {"status": "예정", "memo": "장비 확인"},
            },
            [],
        )
        self.assertNotIn("status", drafted["payload"]["values"])
        self.assertEqual(drafted["payload"]["values"]["memo"], "장비 확인")

        stored = await sync_to_async(ProposedAction.objects.create)(
            session_id=session_id,
            kind=ProposedAction.Kind.CREATE_RECORD,
            payload={
                "database_slug": "daily",
                "title": "오전 점검",
                "values": {"status": "진행중", "memo": "현장"},
                "blocks": [],
            },
        )
        unknown = await sync_to_async(ProposedAction.objects.create)(
            session_id=session_id,
            kind=ProposedAction.Kind.CREATE_RECORD,
            payload={
                "database_slug": "daily",
                "title": "상태 없는 확정",
                "values": {"status": {"name": "시작"}, "memo": "메모"},
                "blocks": [],
            },
        )
        confirmed = await self.client.post(
            f"/session/{session_id}/confirm",
            json={"action_ids": [stored.id, unknown.id]},
            headers=self.headers(),
        )
        self.assertEqual(confirmed.status_code, 200, confirmed.json())
        by_title = {item["title"]: item["record_id"] for item in confirmed.json()["records"]}

        async def values_of(title: str) -> dict:
            record = await sync_to_async(Record.objects.get)(id=by_title[title])
            saved = await sync_to_async(serialize_record)(record)
            return saved["values"]

        spaced = await values_of("오전 점검")
        self.assertEqual(spaced["status"], "진행 중")
        self.assertEqual(spaced["memo"], "현장")
        dropped = await values_of("상태 없는 확정")
        self.assertNotIn("status", dropped)
        self.assertEqual(dropped["memo"], "메모")

    def _stock_item(self, workspace_id: int) -> int:
        workspace = Workspace.objects.get(id=workspace_id)
        database = Database.objects.create(workspace=workspace, name="재고", slug="inventory")
        Property.objects.create(
            database=database, name="품목명", slug="title", type=Property.Type.TITLE
        )
        Property.objects.create(
            database=database, name="현재고", slug="quantity", type=Property.Type.NUMBER
        )
        saved = create_record(
            self.user,
            database.id,
            {"title": "볼트", "values": {"quantity": 10}},
            RecordActivity.Source.USER,
        )
        return saved["id"]

    def _quantity(self, record_id: int) -> str:
        record = Record.objects.get(id=record_id)
        return serialize_record(record)["values"]["quantity"]

    async def test_outbound_over_stock_is_not_applied(self):
        workspace_id = await self._workspace_id()
        record_id = await sync_to_async(self._stock_item)(workspace_id)
        created = await self.client.post(
            "/session",
            json={"workspace_id": workspace_id, "database_slug": "inventory"},
            headers=self.headers(),
        )
        self.assertEqual(created.status_code, 201, created.json())
        session = await sync_to_async(AgentSession.objects.get)(id=created.json()["id"])

        with self.assertRaises(HttpError) as caught:
            await sync_to_async(_dispatch)(
                session,
                self.user,
                "propose_update_record",
                {"record_id": record_id, "values": {"quantity": -90}},
                [],
            )
        self.assertEqual(caught.exception.status_code, 400)
        self.assertIn("현재고는 10", caught.exception.message)
        self.assertEqual(await sync_to_async(self._quantity)(record_id), "10")

        def complete(messages, tools, model=None):
            return {
                "content": "",
                "tool_calls": [
                    {
                        "id": "ship",
                        "name": "propose_update_record",
                        "arguments": {"record_id": record_id, "values": {"quantity": -90}},
                    }
                ],
            }

        with patch("assistant.agent.llm.complete", complete):
            message = await self.client.post(
                f"/session/{session.id}/message",
                json={"content": "100개 출고 완료"},
                headers=self.headers(),
            )
        self.assertEqual(message.status_code, 200, message.json())
        self.assertIn("보유 재고를 초과하는 출고입니다", message.json()["message"]["content"])
        self.assertNotIn("요청을 마치지 못했습니다", message.json()["message"]["content"])
        self.assertEqual(message.json()["proposed_actions"], [])
        self.assertEqual(await sync_to_async(self._quantity)(record_id), "10")

        with self.assertRaises(HttpError):
            await sync_to_async(update_record)(
                self.user,
                record_id,
                {"values": {"quantity": -90}},
                RecordActivity.Source.USER,
            )
        self.assertEqual(await sync_to_async(self._quantity)(record_id), "10")
        cleared = await sync_to_async(update_record)(
            self.user,
            record_id,
            {"values": {"quantity": 0}},
            RecordActivity.Source.USER,
        )
        self.assertEqual(cleared["values"]["quantity"], "0")

    def _stock_pair(self, workspace_id: int) -> tuple[int, int]:
        workspace = Workspace.objects.get(id=workspace_id)
        database = Database.objects.create(workspace=workspace, name="재고", slug="inventory")
        Property.objects.create(
            database=database, name="품목명", slug="title", type=Property.Type.TITLE
        )
        Property.objects.create(
            database=database, name="현재고", slug="quantity", type=Property.Type.NUMBER
        )
        bolt = create_record(
            self.user,
            database.id,
            {"title": "볼트", "values": {"quantity": 10}},
            RecordActivity.Source.USER,
        )
        nut = create_record(
            self.user,
            database.id,
            {"title": "너트", "values": {"quantity": 8}},
            RecordActivity.Source.USER,
        )
        update_record(
            self.user,
            bolt["id"],
            {"values": {"quantity": 7}},
            RecordActivity.Source.AGENT,
        )
        return bolt["id"], nut["id"]

    async def test_stock_correction_restores_the_confirmed_item(self):
        workspace_id = await self._workspace_id()
        bolt_id, nut_id = await sync_to_async(self._stock_pair)(workspace_id)
        created = await self.client.post(
            "/session",
            json={"workspace_id": workspace_id, "database_slug": "inventory"},
            headers=self.headers(),
        )
        self.assertEqual(created.status_code, 201, created.json())
        session_id = created.json()["id"]
        await sync_to_async(ProposedAction.objects.create)(
            session_id=session_id,
            kind=ProposedAction.Kind.UPDATE_RECORD,
            status=ProposedAction.Status.CONFIRMED,
            payload={
                "record_id": bolt_id,
                "database_slug": "inventory",
                "values": {"quantity": 7},
            },
            result={"record_id": bolt_id},
        )

        def complete(messages, tools, model=None):
            if any(item.get("role") == "tool" for item in messages):
                return {"content": "너트로 정정 초안을 만들었습니다.", "tool_calls": []}
            return {
                "content": "",
                "tool_calls": [
                    {
                        "id": "move_nut",
                        "name": "propose_update_record",
                        "arguments": {"record_id": nut_id, "values": {"quantity": 5}},
                    }
                ],
            }

        with patch("assistant.agent.llm.complete", complete):
            message = await self.client.post(
                f"/session/{session_id}/message",
                json={"content": "착오였다. 볼트 말고 너트로 정정해줘"},
                headers=self.headers(),
            )
        self.assertEqual(message.status_code, 200, message.json())
        actions = message.json()["proposed_actions"]
        self.assertEqual(len(actions), 2)
        by_record = {item["payload"]["record_id"]: item for item in actions}
        self.assertEqual(by_record[nut_id]["payload"]["values"]["quantity"], 5)
        self.assertEqual(by_record[bolt_id]["payload"]["values"]["quantity"], "10")
        self.assertEqual(by_record[bolt_id]["status"], "pending")
        self.assertIn("되돌리는 초안", message.json()["message"]["content"])
        self.assertEqual(await sync_to_async(self._quantity)(bolt_id), "7")
        self.assertEqual(await sync_to_async(self._quantity)(nut_id), "8")

        confirmed = await self.client.post(
            f"/session/{session_id}/confirm",
            json={"action_ids": [item["id"] for item in actions]},
            headers=self.headers(),
        )
        self.assertEqual(confirmed.status_code, 200, confirmed.json())
        self.assertEqual(await sync_to_async(self._quantity)(bolt_id), "10")
        self.assertEqual(await sync_to_async(self._quantity)(nut_id), "5")

    async def test_next_turn_sees_confirmed_draft(self):
        workspace_id = await self._workspace_id()
        created = await self.client.post(
            "/session",
            json={"workspace_id": workspace_id, "database_slug": "daily"},
            headers=self.headers(),
        )
        session_id = created.json()["id"]
        seen: dict[str, str] = {}

        def _latest_user(messages) -> str:
            users = [item.get("content") for item in messages if item.get("role") == "user"]
            return users[-1] if users else ""

        def _capture(messages, tools, model=None):
            if any(item.get("role") == "tool" for item in messages):
                return {"content": "출근 초안을 만들었습니다.", "tool_calls": []}
            latest = _latest_user(messages)
            if latest == "아직이야":
                seen["pending"] = messages[0]["content"]
                return {"content": "확정 전입니다.", "tool_calls": []}
            if latest == "제목 바꿔줘":
                seen["confirmed"] = messages[0]["content"]
                seen["history"] = "\n".join(
                    item.get("content") or ""
                    for item in messages
                    if item.get("role") in {"user", "assistant"}
                )
                return {"content": "저장된 출근 기록을 고치겠습니다.", "tool_calls": []}
            return _fake_complete(messages, tools, model)

        with patch("assistant.agent.llm.complete", _capture):
            message = await self.client.post(
                f"/session/{session_id}/message",
                json={"content": "오늘 출근 등록해줘"},
                headers=self.headers(),
            )
            action = message.json()["proposed_actions"][0]
            waiting = await self.client.post(
                f"/session/{session_id}/message",
                json={"content": "아직이야"},
                headers=self.headers(),
            )
            self.assertEqual(waiting.status_code, 200, waiting.json())
            confirmed = await self.client.post(
                f"/session/{session_id}/confirm",
                json={"action_ids": [action["id"]]},
                headers=self.headers(),
            )
            record_id = confirmed.json()["records"][0]["record_id"]
            follow = await self.client.post(
                f"/session/{session_id}/message",
                json={"content": "제목 바꿔줘"},
                headers=self.headers(),
            )
        self.assertEqual(follow.status_code, 200, follow.json())
        self.assertIn(f"id {action['id']} create_record pending", seen["pending"])
        self.assertIn(f"id {action['id']} create_record confirmed", seen["confirmed"])
        self.assertIn(f"record_id {record_id}", seen["confirmed"])
        self.assertIn(confirmed.json()["message"]["content"], seen["history"])

    async def test_outsider_cannot_start_session(self):
        workspace_id = await self._workspace_id()
        response = await self.client.post(
            "/session",
            json={"workspace_id": workspace_id},
            headers=self.headers(self.outsider),
        )
        self.assertEqual(response.status_code, 403)
        listed = await self.client.get(
            f"/session?workspace_id={workspace_id}",
            headers=self.headers(self.outsider),
        )
        self.assertEqual(listed.status_code, 403)

    async def test_attendance_skill_is_loaded_before_draft(self):
        workspace_id = await self._workspace_id()
        database = await sync_to_async(self._ensure_database)(workspace_id, "attendance", "근무 기록")
        await sync_to_async(Property.objects.create)(
            database=database,
            name="근무기록명",
            slug="title",
            type=Property.Type.TITLE,
        )
        created = await self.client.post(
            "/session",
            json={"workspace_id": workspace_id},
            headers=self.headers(),
        )
        session_id = created.json()["id"]

        def _fake_attendance(messages, tools, model=None):
            tool_messages = [item for item in messages if item.get("role") == "tool"]
            if not tool_messages:
                self.assertIn("attendance", messages[0]["content"])
                self.assertIn(self.user.email, messages[0]["content"])
                self.assertNotIn("# 출근", messages[0]["content"])
                return {
                    "content": "",
                    "tool_calls": [
                        {
                            "id": "call_skill",
                            "name": "view_skill",
                            "arguments": {"name": "attendance"},
                        }
                    ],
                }
            if len(tool_messages) == 1:
                self.assertIn("propose_create_record", tool_messages[0]["content"])
                self.assertIn("find_self_employee", tool_messages[0]["content"])
                self.assertIn("이름을 묻지 않습니다", tool_messages[0]["content"])
                self.assertIn("employees", tool_messages[0]["content"])
                self.assertIn("`employee`", tool_messages[0]["content"])
                return {
                    "content": "",
                    "tool_calls": [
                        {
                            "id": "call_create",
                            "name": "propose_create_record",
                            "arguments": {
                                "database_slug": "attendance",
                                "title": "2026-11-01 출근",
                                "values": {},
                            },
                        }
                    ],
                }
            self.assertIn('"status": "confirmed"', tool_messages[-1]["content"])
            self.assertIn("record_id", tool_messages[-1]["content"])
            return {"content": "확정 전이라 반영할 수 없습니다.", "tool_calls": []}

        with patch("assistant.agent.llm.complete", _fake_attendance):
            message = await self.client.post(
                f"/session/{session_id}/message",
                json={"content": "오늘 출근 등록해줘"},
                headers=self.headers(),
            )
        self.assertEqual(message.status_code, 200, message.json())
        action = message.json()["proposed_actions"][0]
        self.assertEqual(action["kind"], "create_record")
        self.assertEqual(action["payload"]["database_slug"], "attendance")
        self.assertEqual(action["status"], "confirmed")
        self.assertIsInstance(action["result"]["record_id"], int)
        self.assertIn("확정되어 반영되었습니다", message.json()["message"]["content"])
        self.assertNotIn("확정 전", message.json()["message"]["content"])
        self.assertEqual(
            await sync_to_async(Record.objects.filter(title="2026-11-01 출근").count)(),
            1,
        )

    async def _session_id(self, workspace_id: int) -> int:
        created = await self.client.post(
            "/session",
            json={"workspace_id": workspace_id},
            headers=self.headers(),
        )
        self.assertEqual(created.status_code, 201, created.json())
        return created.json()["id"]

    async def test_clock_in_word_uses_the_account_name(self):
        self.user.name = "전다운"
        await sync_to_async(self.user.save)(update_fields=["name"])
        workspace_id = await self._workspace_id()
        employees, attendance = await sync_to_async(self._clock_workspace)(workspace_id)
        person = await sync_to_async(create_record)(
            self.user,
            employees.id,
            {"title": "전다운", "values": {"email": "office@koc.kr"}},
            RecordActivity.Source.USER,
        )
        session_id = await self._session_id(workspace_id)

        def _forbid(messages, tools, model=None):
            raise AssertionError("출근은 모델 없이 저장되어야 합니다.")

        with patch("assistant.agent.llm.complete", _forbid):
            message = await self.client.post(
                f"/session/{session_id}/message",
                json={"content": "출근"},
                headers=self.headers(),
            )
        self.assertEqual(message.status_code, 200, message.json())
        self.assertIn("확정되어 반영되었습니다", message.json()["message"]["content"])
        action = message.json()["proposed_actions"][0]
        self.assertEqual(action["status"], "confirmed")
        self.assertEqual(action["payload"]["values"]["employee"], [person["id"]])
        self.assertEqual(action["payload"]["title"], "전다운 출근")
        self.assertRegex(
            action["payload"]["values"]["check_in"],
            r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}$",
        )
        with patch("assistant.agent.llm.complete", _forbid):
            again = await self.client.post(
                f"/session/{session_id}/message",
                json={"content": "출근"},
                headers=self.headers(),
            )
        self.assertEqual(again.status_code, 200, again.json())
        self.assertIn("이미 있습니다", again.json()["message"]["content"])
        self.assertEqual(again.json()["proposed_actions"], [])
        self.assertEqual(
            await sync_to_async(Record.objects.filter(database_id=attendance.id).count)(),
            1,
        )

    async def test_clock_in_word_prefers_the_account_email(self):
        self.user.name = "전다운"
        await sync_to_async(self.user.save)(update_fields=["name"])
        workspace_id = await self._workspace_id()
        employees, attendance = await sync_to_async(self._clock_workspace)(workspace_id)
        by_email = await sync_to_async(create_record)(
            self.user,
            employees.id,
            {"title": "김다른", "values": {"email": self.user.email}},
            RecordActivity.Source.USER,
        )
        await sync_to_async(create_record)(
            self.user,
            employees.id,
            {"title": "전다운", "values": {"email": "office@koc.kr"}},
            RecordActivity.Source.USER,
        )
        session_id = await self._session_id(workspace_id)

        def _forbid(messages, tools, model=None):
            raise AssertionError("출근은 모델 없이 저장되어야 합니다.")

        with patch("assistant.agent.llm.complete", _forbid):
            message = await self.client.post(
                f"/session/{session_id}/message",
                json={"content": "오늘 출근해줘"},
                headers=self.headers(),
            )
        self.assertEqual(message.status_code, 200, message.json())
        self.assertEqual(
            message.json()["proposed_actions"][0]["payload"]["values"]["employee"],
            [by_email["id"]],
        )
        self.assertEqual(
            await sync_to_async(Record.objects.filter(database_id=attendance.id).count)(),
            1,
        )

    async def test_clock_in_word_leaves_an_ambiguous_name_to_the_model(self):
        self.user.name = "전다운"
        await sync_to_async(self.user.save)(update_fields=["name"])
        workspace_id = await self._workspace_id()
        employees, attendance = await sync_to_async(self._clock_workspace)(workspace_id)
        for email in ("one@koc.kr", "two@koc.kr"):
            await sync_to_async(create_record)(
                self.user,
                employees.id,
                {"title": "전다운", "values": {"email": email}},
                RecordActivity.Source.USER,
            )
        session_id = await self._session_id(workspace_id)

        def _ask(messages, tools, model=None):
            return {"content": "같은 이름이 둘입니다.", "tool_calls": []}

        with patch("assistant.agent.llm.complete", _ask):
            message = await self.client.post(
                f"/session/{session_id}/message",
                json={"content": "출근"},
                headers=self.headers(),
            )
        self.assertEqual(message.status_code, 200, message.json())
        self.assertEqual(message.json()["message"]["content"], "같은 이름이 둘입니다.")
        self.assertEqual(message.json()["proposed_actions"], [])
        self.assertEqual(
            await sync_to_async(Record.objects.filter(database_id=attendance.id).count)(),
            0,
        )

    async def test_ai_tools_skip_hidden_seed_databases(self):
        workspace_id = await self._workspace_id()
        created = await self.client.post(
            "/session",
            json={"workspace_id": workspace_id},
            headers=self.headers(),
        )
        session = await sync_to_async(AgentSession.objects.get)(id=created.json()["id"])
        listed = await sync_to_async(_dispatch)(session, self.user, "list_databases", {}, [])
        slugs = {item["slug"] for item in listed}
        self.assertIn("daily", slugs)
        self.assertEqual(slugs & {"hr", "gov", "purchase", "sales", "docs"}, set())

        for name, arguments in (
            ("get_database_schema", {"database_slug": "hr"}),
            ("query_records", {"database_slug": "sales"}),
            ("propose_create_record", {"database_slug": "gov", "title": "과제"}),
        ):
            with self.assertRaises(HttpError) as caught:
                await sync_to_async(_dispatch)(session, self.user, name, arguments, [])
            self.assertEqual(caught.exception.status_code, 404, name)

        hr = await sync_to_async(Database.objects.get)(workspace_id=workspace_id, slug="hr")
        hidden_record = await sync_to_async(create_record)(
            self.user, hr.id, {"title": "숨김 행"}, RecordActivity.Source.USER
        )
        with self.assertRaises(HttpError) as caught:
            await sync_to_async(_dispatch)(
                session,
                self.user,
                "propose_update_record",
                {"record_id": hidden_record["id"], "title": "바꿈"},
                [],
            )
        self.assertEqual(caught.exception.status_code, 404)
        merged = await sync_to_async(_dispatch)(session, self.user, "query_records", {}, [])
        self.assertNotIn("숨김 행", [item["title"] for item in merged["data"]])

    async def test_confirm_still_applies_existing_hidden_draft(self):
        workspace_id = await self._workspace_id()
        created = await self.client.post(
            "/session",
            json={"workspace_id": workspace_id},
            headers=self.headers(),
        )
        session_id = created.json()["id"]
        action = await sync_to_async(ProposedAction.objects.create)(
            session_id=session_id,
            kind=ProposedAction.Kind.CREATE_RECORD,
            payload={"database_slug": "hr", "title": "예전 초안", "values": {}, "blocks": []},
        )
        confirmed = await self.client.post(
            f"/session/{session_id}/confirm",
            json={"action_ids": [action.id]},
            headers=self.headers(),
        )
        self.assertEqual(confirmed.status_code, 200, confirmed.json())
        self.assertTrue(
            await sync_to_async(
                Record.objects.filter(title="예전 초안", database__slug="hr").exists
            )()
        )

    async def test_scoped_session_can_read_related_databases(self):
        workspace_id = await self._workspace_id()
        await sync_to_async(self._link_attendance)(workspace_id)
        created = await self.client.post(
            "/session",
            json={"workspace_id": workspace_id, "database_slug": "attendance"},
            headers=self.headers(),
        )
        self.assertEqual(created.status_code, 201, created.json())
        session = await sync_to_async(AgentSession.objects.get)(id=created.json()["id"])

        schema = await sync_to_async(_dispatch)(
            session,
            self.user,
            "get_database_schema",
            {"database_slug": "employees"},
            [],
        )
        self.assertEqual(schema["slug"], "employees")
        listed = await sync_to_async(_dispatch)(session, self.user, "list_databases", {}, [])
        self.assertEqual({item["slug"] for item in listed}, {"attendance", "employees"})
        queried = await sync_to_async(_dispatch)(
            session,
            self.user,
            "query_records",
            {"database_slug": "employees"},
            [],
        )
        self.assertEqual(queried["count"], 0)

        with self.assertRaises(HttpError) as caught:
            await sync_to_async(_dispatch)(
                session,
                self.user,
                "query_records",
                {"database_slug": "hr"},
                [],
            )
        self.assertEqual(caught.exception.status_code, 400)
        with self.assertRaises(HttpError) as caught:
            await sync_to_async(_dispatch)(
                session,
                self.user,
                "propose_create_record",
                {"database_slug": "employees", "title": "임직원"},
                [],
            )
        self.assertEqual(caught.exception.status_code, 400)

    async def test_skill_draft_is_saved_on_confirm(self):
        workspace_id = await self._workspace_id()
        created = await self.client.post(
            "/session",
            json={"workspace_id": workspace_id},
            headers=self.headers(),
        )
        session_id = created.json()["id"]

        def _fake_skill(messages, tools, model=None):
            if any(item.get("role") == "tool" for item in messages):
                return {"content": "스킬 초안을 만들었습니다.", "tool_calls": []}
            return {
                "content": "",
                "tool_calls": [
                    {
                        "id": "call_skill",
                        "name": "propose_create_skill",
                        "arguments": {
                            "name": "field_note",
                            "description": "현장 메모를 남길 때 씁니다.",
                            "body": "daily 영역에 메모 초안을 만듭니다.",
                        },
                    }
                ],
            }

        with patch("assistant.agent.llm.complete", _fake_skill):
            message = await self.client.post(
                f"/session/{session_id}/message",
                json={"content": "현장 메모 스킬을 만들어줘"},
                headers=self.headers(),
            )
        self.assertEqual(message.status_code, 200, message.json())
        action = message.json()["proposed_actions"][0]
        self.assertEqual(action["kind"], "create_skill")
        self.assertEqual(await sync_to_async(Skill.objects.filter(name="field_note").count)(), 0)

        listed = await self.client.get(
            f"/skill?workspace_id={workspace_id}",
            headers=self.headers(),
        )
        self.assertEqual(listed.status_code, 200, listed.json())
        self.assertNotIn("field_note", [item["name"] for item in listed.json()])

        confirmed = await self.client.post(
            f"/session/{session_id}/confirm",
            json={"action_ids": [action["id"]]},
            headers=self.headers(),
        )
        self.assertEqual(confirmed.status_code, 200, confirmed.json())
        self.assertEqual(confirmed.json()["records"], [])
        self.assertEqual(confirmed.json()["skills"][0]["name"], "field_note")

        listed = await self.client.get(
            f"/skill?workspace_id={workspace_id}",
            headers=self.headers(),
        )
        saved = next(item for item in listed.json() if item["name"] == "field_note")
        self.assertEqual(saved["source"], "user")
        self.assertEqual(saved["body"], "daily 영역에 메모 초안을 만듭니다.")

    async def test_bundled_skill_name_and_update_are_rejected(self):
        workspace_id = await self._workspace_id()
        created = await self.client.post(
            "/skill",
            json={
                "workspace_id": workspace_id,
                "name": "attendance",
                "description": "다른 출근",
                "body": "다른 절차",
            },
            headers=self.headers(),
        )
        self.assertEqual(created.status_code, 400)

        session = await self.client.post(
            "/session",
            json={"workspace_id": workspace_id},
            headers=self.headers(),
        )
        stored = await sync_to_async(AgentSession.objects.get)(id=session.json()["id"])
        with self.assertRaises(HttpError) as caught:
            await sync_to_async(_dispatch)(
                stored,
                self.user,
                "propose_update_skill",
                {"name": "attendance", "body": "바꾸기"},
                [],
            )
        self.assertEqual(caught.exception.status_code, 400)

    async def test_outsider_cannot_list_skills(self):
        workspace_id = await self._workspace_id()
        listed = await self.client.get(
            f"/skill?workspace_id={workspace_id}",
            headers=self.headers(self.outsider),
        )
        self.assertEqual(listed.status_code, 403)
        created = await self.client.post(
            "/skill",
            json={
                "workspace_id": workspace_id,
                "name": "field_note",
                "description": "현장 메모를 남길 때 씁니다.",
                "body": "daily 영역에 메모 초안을 만듭니다.",
            },
            headers=self.headers(self.outsider),
        )
        self.assertEqual(created.status_code, 403)

    async def test_user_selects_model_for_the_next_message(self):
        listed = await self.client.get("/model", headers=self.headers())
        self.assertEqual(listed.status_code, 200, listed.json())
        self.assertEqual(listed.json()["selected"], "gpt-6-luna")
        self.assertEqual(len(listed.json()["models"]), 6)
        self.assertEqual(
            {item["provider"] for item in listed.json()["models"]},
            {"openai", "anthropic"},
        )

        saved = await self.client.put(
            "/model",
            json={"model": "claude-sonnet-5-5"},
            headers=self.headers(),
        )
        self.assertEqual(saved.status_code, 200, saved.json())
        self.assertEqual(saved.json()["selected"], "claude-sonnet-5-5")

        rejected = await self.client.put(
            "/model",
            json={"model": "gpt-4o-mini"},
            headers=self.headers(),
        )
        self.assertEqual(rejected.status_code, 400)

        workspace_id = await self._workspace_id()
        session = await self.client.post(
            "/session",
            json={"workspace_id": workspace_id},
            headers=self.headers(),
        )
        seen = {}

        def _fake_model(messages, tools, model=None):
            seen["model"] = model
            return {"content": "확인했습니다.", "tool_calls": []}

        with patch("assistant.agent.llm.complete", _fake_model):
            message = await self.client.post(
                f"/session/{session.json()['id']}/message",
                json={"content": "오늘 일정 알려줘"},
                headers=self.headers(),
            )
        self.assertEqual(message.status_code, 200, message.json())
        self.assertEqual(seen["model"], "claude-sonnet-5-5")

        with patch("assistant.agent.llm.complete", _fake_model):
            overridden = await self.client.post(
                f"/session/{session.json()['id']}/message",
                json={"content": "다시 알려줘", "model": "gpt-6.1-sol"},
                headers=self.headers(),
            )
        self.assertEqual(overridden.status_code, 200, overridden.json())
        self.assertEqual(seen["model"], "gpt-6.1-sol")

    async def test_delete_session_hides_it_from_list_and_detail(self):
        workspace_id = await self._workspace_id()
        created = await self.client.post(
            "/session",
            json={"workspace_id": workspace_id},
            headers=self.headers(),
        )
        session_id = created.json()["id"]
        deleted = await self.client.delete(
            f"/session/{session_id}",
            headers=self.headers(),
        )
        self.assertEqual(deleted.status_code, 204)
        listed = await self.client.get("/session", headers=self.headers())
        self.assertNotIn(session_id, [item["id"] for item in listed.json()])
        detail = await self.client.get(
            f"/session/{session_id}",
            headers=self.headers(),
        )
        self.assertEqual(detail.status_code, 404)
        missing = await self.client.delete("/session/999999", headers=self.headers())
        self.assertEqual(missing.status_code, 404)

    async def test_trip_proposal_folds_end_date_into_period(self):
        workspace_id = await self._workspace_id()
        trip = await sync_to_async(self._ensure_database)(workspace_id, "trip", "출장")
        await sync_to_async(Property.objects.create)(
            database=trip,
            name="출장기간",
            slug="period",
            type=Property.Type.DATE,
        )
        session = await self.client.post(
            "/session",
            json={"workspace_id": workspace_id, "database_slug": "trip"},
            headers=self.headers(),
        )
        stored = await sync_to_async(AgentSession.objects.get)(id=session.json()["id"])
        action = await sync_to_async(_dispatch)(
            stored,
            self.user,
            "propose_create_record",
            {
                "database_slug": "trip",
                "title": "부산",
                "values": {"start_date": "2026-11-04", "end_date": "2026-11-06"},
            },
            [],
        )
        period = action["payload"]["values"]["period"]
        self.assertEqual(period["start"], "2026-11-04")
        self.assertEqual(period["end"], "2026-11-06")
        self.assertNotIn("end_date", action["payload"]["values"])

    def _leave_database(self, workspace_id: int) -> Database:
        database = self._ensure_database(workspace_id, "leave", "휴가")
        for name, slug, prop_type in (
            ("휴가신청명", "title", Property.Type.TITLE),
            ("휴가사유", "reason", Property.Type.TEXT),
            ("시작일", "start_date", Property.Type.DATE),
            ("종료일", "end_date", Property.Type.DATE),
        ):
            Property.objects.create(database=database, name=name, slug=slug, type=prop_type)
        return database

    async def test_pending_leave_revision_survives_an_unfinished_turn(self):
        workspace_id = await self._workspace_id()
        await sync_to_async(self._leave_database)(workspace_id)
        session = await self.client.post(
            "/session",
            json={"workspace_id": workspace_id},
            headers=self.headers(),
        )
        session_id = session.json()["id"]
        stored = await sync_to_async(AgentSession.objects.get)(id=session_id)
        created = await sync_to_async(_dispatch)(
            stored,
            self.user,
            "propose_create_record",
            {
                "database_slug": "leave",
                "title": "11월 연차",
                "values": {
                    "reason": "개인사유",
                    "start_date": "2026-11-27",
                    "end_date": "2026-11-27",
                },
            },
            [],
        )
        self.assertEqual(created["payload"]["values"]["start_date"], "2026-11-27")
        self.assertNotIn("period", created["payload"]["values"])
        action_id = created["id"]
        seen: dict[str, str] = {}

        def complete(messages, tools, model=None):
            seen["system"] = messages[0]["content"]
            if not any(item.get("role") == "tool" for item in messages):
                return {
                    "content": "",
                    "tool_calls": [
                        {
                            "id": "revise_leave",
                            "name": "revise_pending_action",
                            "arguments": {
                                "action_id": action_id,
                                "values": {"reason": "병가", "end_date": "2026-11-28"},
                            },
                        }
                    ],
                }
            return {
                "content": "",
                "tool_calls": [
                    {
                        "id": "query_leave_again",
                        "name": "query_records",
                        "arguments": {"database_slug": "leave", "q": "연차"},
                    }
                ],
            }

        with patch("assistant.agent.llm.complete", complete):
            message = await self.client.post(
                f"/session/{session_id}/message",
                json={"content": "휴가 사유를 병가로 바꾸고 종료일을 28일로 해줘"},
                headers=self.headers(),
            )
        self.assertEqual(message.status_code, 200, message.json())
        self.assertNotIn("요청을 마치지 못했습니다", message.json()["message"]["content"])
        self.assertIn("확정하기 전에는 저장되지 않습니다", message.json()["message"]["content"])
        self.assertIn("revise_pending_action", seen["system"])
        self.assertIn("record_id가 없습니다", seen["system"])
        action = message.json()["proposed_actions"][0]
        self.assertEqual(action["id"], action_id)
        self.assertEqual(action["status"], "pending")
        self.assertEqual(action["payload"]["values"]["reason"], "병가")
        self.assertEqual(action["payload"]["values"]["end_date"], "2026-11-28")
        self.assertEqual(action["payload"]["values"]["start_date"], "2026-11-27")
        self.assertEqual(
            await sync_to_async(ProposedAction.objects.filter(session_id=session_id).count)(),
            1,
        )

    async def test_update_tool_revises_a_pending_leave_when_the_record_is_missing(self):
        workspace_id = await self._workspace_id()
        await sync_to_async(self._leave_database)(workspace_id)
        session = await self.client.post(
            "/session",
            json={"workspace_id": workspace_id},
            headers=self.headers(),
        )
        stored = await sync_to_async(AgentSession.objects.get)(id=session.json()["id"])
        created = await sync_to_async(_dispatch)(
            stored,
            self.user,
            "propose_create_record",
            {
                "database_slug": "leave",
                "title": "11월 연차",
                "values": {"reason": "개인사유", "start_date": "2026-11-27"},
            },
            [],
        )
        await sync_to_async(Record.objects.filter(id=created["id"]).delete)()
        revised = await sync_to_async(_dispatch)(
            stored,
            self.user,
            "propose_update_record",
            {"record_id": created["id"], "values": {"reason": "경조사"}},
            [],
        )
        self.assertEqual(revised["id"], created["id"])
        self.assertEqual(revised["kind"], "create_record")
        self.assertEqual(revised["payload"]["values"]["reason"], "경조사")
        self.assertEqual(revised["payload"]["values"]["start_date"], "2026-11-27")

    async def test_mail_bundled_skill_and_send_confirm(self):
        workspace_id = await self._workspace_id()
        listed = await self.client.get(
            f"/skill?workspace_id={workspace_id}",
            headers=self.headers(),
        )
        self.assertEqual(listed.status_code, 200, listed.json())
        mail_skill = next(item for item in listed.json() if item["name"] == "mail")
        self.assertEqual(mail_skill["source"], "bundled")
        self.assertIsNone(mail_skill["id"])

        session = await self.client.post(
            "/session",
            json={"workspace_id": workspace_id},
            headers=self.headers(),
        )
        session_id = session.json()["id"]
        stored = await sync_to_async(AgentSession.objects.get)(id=session_id)
        action = await sync_to_async(_dispatch)(
            stored,
            self.user,
            "propose_send_mail",
            {
                "to": ["client@example.com"],
                "subject": "회신",
                "body": "확인했습니다.",
            },
            [],
        )
        self.assertEqual(action["kind"], "send_mail")

        with patch(
            "assistant.agent.mail_service.send_message",
            return_value={
                "sender": "owner@daum.net",
                "to": ["client@example.com"],
                "cc": [],
                "bcc": [],
                "subject": "회신",
            },
        ) as sent:
            confirmed = await self.client.post(
                f"/session/{session_id}/confirm",
                json={"action_ids": [action["id"]]},
                headers=self.headers(),
            )
        self.assertEqual(confirmed.status_code, 200, confirmed.json())
        self.assertEqual(confirmed.json()["records"], [])
        self.assertEqual(confirmed.json()["skills"], [])
        self.assertEqual(confirmed.json()["mails"][0]["subject"], "회신")

    async def test_company_mail_draft_shows_the_sender_and_sends_as_the_company(self):
        workspace_id = await self._workspace_id()
        session = await self.client.post("/session", json={"workspace_id": workspace_id}, headers=self.headers())
        session_id = session.json()["id"]
        stored = await sync_to_async(AgentSession.objects.get)(id=session_id)
        arguments = {"to": ["client@example.com"], "subject": "제출", "body": "본문", "send_as": "representative"}
        with self.assertRaises(HttpError) as missing:
            await sync_to_async(_dispatch)(stored, self.user, "propose_send_mail", arguments, [])
        self.assertEqual(missing.exception.status_code, 400)
        await RepresentativeMailAccount.objects.acreate(
            workspace_id=workspace_id, address="ceo@company.example", username="ceo", password_encrypted="x"
        )
        action = await sync_to_async(_dispatch)(stored, self.user, "propose_send_mail", arguments, [])
        self.assertEqual(action["payload"]["sender"], "ceo@company.example")
        result = {"sender": "ceo@company.example", "to": ["client@example.com"], "cc": [], "bcc": [], "subject": "제출"}
        with patch("assistant.agent.mail_service.send_message", return_value=result) as sent:
            confirmed = await self.client.post(
                f"/session/{session_id}/confirm", json={"action_ids": [action["id"]]}, headers=self.headers()
            )
        self.assertEqual(confirmed.status_code, 200, confirmed.json())
        self.assertEqual(sent.call_args.kwargs["send_as"], "representative")
        self.assertEqual(sent.call_args.kwargs["workspace_id"], workspace_id)

    async def test_mail_draft_shows_attachment_and_sends_it_on_confirm(self):
        workspace_id = await self._workspace_id()
        session = await self.client.post(
            "/session",
            json={"workspace_id": workspace_id},
            headers=self.headers(),
        )
        session_id = session.json()["id"]
        stored = await sync_to_async(AgentSession.objects.get)(id=session_id)
        arguments = {
            "to": ["client@example.com"],
            "subject": "전달",
            "body": "첨부를 전달합니다.",
            "attachments": [{"source": "mail", "uid": "7", "part_id": "2"}],
        }
        part = {
            "part_id": "2",
            "filename": "견적 요청서.pdf",
            "content_type": "application/pdf",
            "size": 10,
        }
        with patch(
            "assistant.agent.mail_service.get_message", return_value={"attachments": [part]}
        ):
            action = await sync_to_async(_dispatch)(
                stored, self.user, "propose_send_mail", arguments, []
            )
            with self.assertRaises(HttpError) as missing:
                await sync_to_async(_dispatch)(
                    stored,
                    self.user,
                    "propose_send_mail",
                    {**arguments, "attachments": [{"source": "mail", "uid": "7", "part_id": "9"}]},
                    [],
                )
        self.assertEqual(missing.exception.status_code, 404)
        expected = {"source": "mail", "uid": "7", "folder": "INBOX", **part}
        self.assertEqual(action["payload"]["attachments"], [expected])

        sent_file = {"filename": "견적 요청서.pdf", "content_type": "application/pdf", "size": 10}
        with patch(
            "assistant.agent.mail_service.send_message",
            return_value={
                "sender": "owner@daum.net",
                "to": ["client@example.com"],
                "cc": [],
                "bcc": [],
                "subject": "전달",
                "attachments": [sent_file],
            },
        ) as sent:
            confirmed = await self.client.post(
                f"/session/{session_id}/confirm",
                json={"action_ids": [action["id"]]},
                headers=self.headers(),
            )
        self.assertEqual(confirmed.status_code, 200, confirmed.json())
        self.assertEqual(sent.call_args.kwargs["attachment_refs"], [expected])
        self.assertEqual(confirmed.json()["mails"][0]["attachments"], [sent_file])

    async def test_web_search_skill_reads_the_web_without_a_draft(self):
        workspace_id = await self._workspace_id()
        listed = await self.client.get(
            f"/skill?workspace_id={workspace_id}",
            headers=self.headers(),
        )
        skill = next(item for item in listed.json() if item["name"] == "web_search")
        self.assertEqual(skill["source"], "bundled")
        self.assertIsNone(skill["id"])
        self.assertIn("정부지원사업", skill["description"])
        self.assertIn("web_search", skill["body"])
        self.assertIn("출처 URL", skill["body"])
        self.assertIn("iris.go.kr", skill["body"])

        rejected = await self.client.post(
            "/skill",
            json={
                "workspace_id": workspace_id,
                "name": "web_search",
                "description": "다른 검색",
                "body": "다른 절차",
            },
            headers=self.headers(),
        )
        self.assertEqual(rejected.status_code, 400)

        session = await self.client.post(
            "/session",
            json={"workspace_id": workspace_id},
            headers=self.headers(),
        )
        stored = await sync_to_async(AgentSession.objects.get)(id=session.json()["id"])
        source = "https://www.bizinfo.go.kr/notice/123"
        with patch(
            "assistant.agent.search_web",
            return_value={
                "query": "2026 중소기업 정부지원사업",
                "results": [
                    {
                        "title": "기술혁신 지원",
                        "url": source,
                        "content": "중소기업 기술개발 지원",
                        "score": 0.8,
                    }
                ],
            },
        ) as searched:
            output = await sync_to_async(_dispatch)(
                stored,
                self.user,
                "web_search",
                {"query": "2026 중소기업 정부지원사업", "max_results": 3},
                [],
            )
        self.assertEqual(output["results"][0]["url"], source)
        searched.assert_called_once()
        self.assertEqual(searched.call_args.kwargs["max_results"], 3)
        self.assertEqual(await sync_to_async(ProposedAction.objects.count)(), 0)
        self.assertIn("web_search", [tool["function"]["name"] for tool in _TOOLS])

    async def test_estimate_skill_confirms_into_docx(self):
        workspace_id = await self._workspace_id()
        listed = await self.client.get(
            f"/skill?workspace_id={workspace_id}",
            headers=self.headers(),
        )
        estimate_skill = next(item for item in listed.json() if item["name"] == "estimate")
        self.assertEqual(estimate_skill["source"], "bundled")
        self.assertIsNone(estimate_skill["id"])
        self.assertIn("propose_create_estimate", estimate_skill["body"])
        rejected = await self.client.post(
            "/skill",
            json={
                "workspace_id": workspace_id,
                "name": "estimate",
                "description": "다른 견적서",
                "body": "다른 절차",
            },
            headers=self.headers(),
        )
        self.assertEqual(rejected.status_code, 400)

        session = await self.client.post(
            "/session",
            json={"workspace_id": workspace_id},
            headers=self.headers(),
        )
        session_id = session.json()["id"]
        stored = await sync_to_async(AgentSession.objects.get)(id=session_id)
        action = await sync_to_async(_dispatch)(
            stored,
            self.user,
            "propose_create_estimate",
            example_payload(),
            [],
        )
        self.assertEqual(action["kind"], "create_estimate")
        self.assertNotIn("total", action["payload"])
        self.assertNotIn("docx_base64", action["payload"])

        with self.assertRaises(HttpError):
            await sync_to_async(_dispatch)(
                stored,
                self.user,
                "propose_create_estimate",
                {**example_payload(), "devices": [{**example_payload()["devices"][0], "part_unit_price": None}]},
                [],
            )

        confirmed = await self.client.post(
            f"/session/{session_id}/confirm",
            json={"action_ids": [action["id"]]},
            headers=self.headers(),
        )
        self.assertEqual(confirmed.status_code, 200, confirmed.json())
        document = confirmed.json()["estimates"][0]
        self.assertEqual(document["total"], 677600)
        self.assertEqual(document["vat"], 61600)
        self.assertEqual(document["supply_amount"], 616000)
        self.assertTrue(base64.b64decode(document["docx_base64"]).startswith(b"PK"))
        self.assertEqual(confirmed.json()["records"], [])


    def _repair_stock(self, workspace_id: int, quantity: int) -> int:
        workspace = Workspace.objects.get(id=workspace_id)
        database = Database.objects.create(workspace=workspace, name="재고", slug="inventory")
        Property.objects.create(database=database, name="품목명", slug="title", type=Property.Type.TITLE)
        Property.objects.create(database=database, name="현재고", slug="quantity", type=Property.Type.NUMBER)
        saved = create_record(
            self.user, database.id, {"title": "인버터", "values": {"quantity": quantity}}, "user"
        )
        return saved["id"]

    def _quantity(self, record_id: int) -> str:
        return export_values(Record.objects.get(id=record_id))["quantity"]

    async def test_repair_confirm_issues_and_deducts_stock(self):
        workspace_id = await self._workspace_id()
        item_id = await sync_to_async(self._repair_stock)(workspace_id, 3)
        session = await self.client.post(
            "/session", json={"workspace_id": workspace_id}, headers=self.headers()
        )
        session_id = session.json()["id"]
        stored = await sync_to_async(AgentSession.objects.get)(id=session_id)

        def arguments(name: str, qty: int) -> dict:
            return {
                "client": "LG유플러스",
                "department": "인천운영팀",
                "received_on": "2026-09-01",
                "completed_on": "2026-09-18",
                "devices": [{"serial": "LP1", "parts": [{"name": name, "action": "교체", "qty": qty}]}],
            }

        async def propose(name: str, qty: int) -> dict:
            return await sync_to_async(_dispatch)(
                stored, self.user, "propose_create_repair", arguments(name, qty), []
            )

        async def confirm(action: dict):
            return await self.client.post(
                f"/session/{session_id}/confirm",
                json={"action_ids": [action["id"]]},
                headers=self.headers(),
            )

        with self.assertRaises(HttpError) as caught:
            await propose("하네스", 1)
        self.assertIn("LP1 하네스", caught.exception.message)

        action = await propose("인버터", 1)
        self.assertEqual(action["kind"], "create_repair")
        self.assertEqual(action["payload"]["stock"][0]["remaining"], 2)
        self.assertEqual(await sync_to_async(self._quantity)(item_id), "3")
        confirmed = await confirm(action)
        self.assertEqual(confirmed.status_code, 200, confirmed.content)
        repair = confirmed.json()["repairs"][0]
        self.assertEqual(repair["document_no"], "ESLP440P AS-2026-09-001")
        self.assertIn("인버터 -1", confirmed.json()["message"]["content"])
        self.assertEqual(await sync_to_async(self._quantity)(item_id), "2")

        grown = await propose("인버터", 3)
        self.assertEqual(grown["payload"]["stock"][0]["shortage"], 1)
        await sync_to_async(update_record)(self.user, item_id, {"values": {"quantity": 1}}, "user")
        self.assertEqual((await confirm(grown)).status_code, 409)
        self.assertEqual(await sync_to_async(self._quantity)(item_id), "1")
        known = await confirm(await propose("인버터", 3))
        self.assertEqual(known.status_code, 200, known.content)
        self.assertIn("부족 2", known.json()["message"]["content"])
        self.assertEqual(await sync_to_async(self._quantity)(item_id), "0")


class EstimateSkillFileTests(SimpleTestCase):
    def test_bundled_skill_points_at_the_file_tool(self):
        skills = {item["name"]: item for item in skillbook.load_bundled()}
        self.assertEqual(skills["estimate"]["source"], "bundled")
        self.assertIn("revise_pending_action", skills["leave"]["body"])
        self.assertIn("start_date", skills["leave"]["body"])
        self.assertIn("`period`로 합치지 않습니다", skills["leave"]["body"])
        self.assertIn("propose_create_estimate", skills["estimate"]["body"])
        self.assertIn("6대", skills["estimate"]["body"])
        self.assertIn("미리보기", skills["estimate"]["body"])
        self.assertIn("PDF", skills["estimate"]["body"])
        self.assertIn("estimate", skills["quote"]["body"])
        names = [tool["function"]["name"] for tool in _TOOLS]
        self.assertIn("propose_create_estimate", names)

    def test_schedule_skill_drafts_into_daily(self):
        skills = {item["name"]: item for item in skillbook.load_bundled()}
        body = skills["schedule"]["body"]
        self.assertIn("`database_slug`는 `daily`", body)
        self.assertIn("values.memo", body)
        self.assertNotIn("`tasks`", body)

    def test_confirmed_payload_becomes_docx_without_stored_amounts(self):
        draft = draft_from_payload(example_payload())
        stored = draft.model_dump(mode="json")
        self.assertNotIn("total", stored)
        self.assertNotIn("docx_base64", stored)
        document = document_payload(EstimateDraft.model_validate(stored))
        self.assertEqual(document["supply_amount"], 616000)
        self.assertEqual(document["vat"], 61600)
        self.assertEqual(document["total"], 677600)
        self.assertTrue(base64.b64decode(document["docx_base64"]).startswith(b"PK"))

    def test_missing_price_is_rejected_before_a_file(self):
        payload = example_payload()
        payload["devices"][0]["part_unit_price"] = None
        with self.assertRaisesMessage(EstimateError, "부품 단가가 필요합니다."):
            draft_from_payload(payload)
