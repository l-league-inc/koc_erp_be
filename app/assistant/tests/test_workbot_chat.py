from unittest.mock import patch

from asgiref.sync import sync_to_async
from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import TestCase
from ninja.testing import TestAsyncClient

from assistant.api import workbot_router
from assistant.models import Workbot, WorkbotChatMessage, WorkbotRun
from assistant.workbot_result import build_result
from user.utils import get_access_token
from workspace.models import Database, Record, Workspace, WorkspaceMember
from workspace.seed import seed_koc_workspace
from workspace.utils import create_record, export_values

User = get_user_model()


class WorkbotChatFixture(TestCase):
    def setUp(self):
        cache.clear()
        self.client = TestAsyncClient(workbot_router)
        self.user = User.objects.create_user(
            email="owner@example.com",
            password="password1234!",
            status=User.UserStatusChoice.ACTIVE,
            name="박승원",
        )
        seed_koc_workspace()
        self.workspace = Workspace.objects.get(slug="koc")
        self.member = User.objects.create_user(
            email="member@example.com",
            password="password1234!",
            status=User.UserStatusChoice.ACTIVE,
        )
        WorkspaceMember.objects.get_or_create(
            workspace=self.workspace,
            user=self.member,
            defaults={"role": WorkspaceMember.Role.MEMBER},
        )
        self.outsider = User.objects.create_user(
            email="outsider@example.com",
            password="password1234!",
            status=User.UserStatusChoice.ACTIVE,
        )
        WorkspaceMember.objects.filter(user=self.outsider).delete()

    def headers(self, user=None):
        user = user or self.user
        token, _expires = get_access_token({"user_id": user.id, "env": settings.DJANGO_ENV_NAME})
        return {"Authorization": f"Bearer {token}"}

    def _notify_bot(self) -> Workbot:
        return Workbot.objects.create(
            workspace=self.workspace,
            owner=self.user,
            name="근태 마감 알림봇",
            description="대기 중인 근태를 알립니다",
            instruction="대기 건을 알려줘",
            spec={
                "action": "notify",
                "filters": [{"property": "status", "op": "eq", "value": "대기"}],
                "notify_user_ids": [],
                "message": "미작성 업무가 있습니다",
                "requires_confirmation": False,
            },
            schedule="30 9 * * *",
            enabled=True,
            database_slug="hr",
        )

    def _waiting_record(self) -> int:
        hr = Database.objects.get(workspace=self.workspace, slug="hr")
        return create_record(self.user, hr.id, {"title": "미작성", "values": {"status": "대기"}}, "user")["id"]

    @staticmethod
    def _fake_json(route: dict, draft: dict | None = None):
        systems: list[str] = []

        def fake(messages, model=""):
            system = messages[0]["content"]
            systems.append(system)
            if "대화방의 안내자" in system:
                return route
            if "워크봇 설계자" in system and draft is not None:
                return draft
            raise AssertionError(system[:40])

        return fake, systems


class WorkbotChatSendTests(WorkbotChatFixture):
    async def test_chat_runs_matching_bot_and_links_run(self):
        bot = await sync_to_async(self._notify_bot)()
        record_id = await sync_to_async(self._waiting_record)()
        fake, systems = self._fake_json(
            {"decision": "run", "workbot_id": bot.id, "reply": "근태 마감 알림봇을 실행합니다."}
        )
        with patch("assistant.llm.complete_json", fake):
            sent = await self.client.post(
                "/chat",
                json={"workspace_id": self.workspace.id, "content": "미작성 근태 지금 알려줘"},
                headers=self.headers(),
            )
        self.assertEqual(sent.status_code, 201, sent.json())
        self.assertIn(f"id={bot.id} | 이름=근태 마감 알림봇", systems[0])
        asked = sent.json()["user_message"]
        reply = sent.json()["reply"]
        self.assertEqual((asked["role"], asked["content"], asked["decision"]), ("user", "미작성 근태 지금 알려줘", ""))
        self.assertIsNone(asked["run_id"])
        self.assertEqual(reply["role"], "assistant")
        self.assertEqual(reply["decision"], "run")
        self.assertEqual(reply["content"], "근태 마감 알림봇을 실행합니다.")
        self.assertEqual(reply["workbot_id"], bot.id)
        self.assertIsNotNone(reply["run_id"])
        self.assertIsNone(reply["draft"])
        run = reply["run"]
        self.assertEqual(run["id"], reply["run_id"])
        self.assertEqual(run["status"], "success")
        self.assertEqual((run["step_index"], run["step_total"], run["step_name"]), (2, 2, "완료"))
        self.assertEqual(run["result"]["items"], [{"record_id": record_id, "title": "미작성", "status": "대기"}])

        history = await self.client.get(f"/chat?workspace_id={self.workspace.id}", headers=self.headers())
        self.assertEqual(history.status_code, 200, history.json())
        messages = history.json()["messages"]
        self.assertEqual([item["id"] for item in messages], [reply["id"], asked["id"]])
        self.assertEqual(messages[0]["run"]["id"], reply["run_id"])
        self.assertIsNone(history.json()["next_before_id"])

        detail = await self.client.get(f"/run/{reply['run_id']}", headers=self.headers())
        self.assertEqual(detail.status_code, 200, detail.json())
        self.assertEqual(detail.json()["result"]["summary"], "미작성 업무가 있습니다 (1건)")

    async def test_chat_returns_draft_when_no_bot_matches(self):
        draft = {
            "name": "주간 회의록 정리봇",
            "description": "매주 회의록을 정리합니다",
            "database_slug": "daily",
            "schedule": "0 9 * * 1",
            "estimated_minutes": 15,
            "spec": {"action": "agent", "filters": [], "notify_user_ids": [], "message": "회의록 정리"},
        }
        fake, systems = self._fake_json({"decision": "run", "workbot_id": 99999, "reply": ""}, draft)
        with patch("assistant.llm.complete_json", fake):
            sent = await self.client.post(
                "/chat",
                json={"workspace_id": self.workspace.id, "content": "매주 월요일 회의록을 정리해줘"},
                headers=self.headers(),
            )
        self.assertEqual(sent.status_code, 201, sent.json())
        self.assertEqual(len(systems), 2)
        reply = sent.json()["reply"]
        self.assertEqual(reply["decision"], "draft")
        self.assertIsNone(reply["workbot_id"])
        self.assertIsNone(reply["run"])
        self.assertTrue(reply["content"].startswith("맞는 워크봇이 없어"))
        self.assertEqual(reply["draft"]["name"], "주간 회의록 정리봇")
        self.assertEqual(reply["draft"]["instruction"], "매주 월요일 회의록을 정리해줘")
        self.assertEqual(reply["draft"]["spec"]["action"], "agent")
        self.assertEqual(await sync_to_async(Workbot.objects.count)(), 0)
        self.assertEqual(await sync_to_async(WorkbotRun.objects.count)(), 0)

    async def test_member_gets_select_instead_of_running_someone_elses_bot(self):
        bot = await sync_to_async(self._notify_bot)()
        fake, _systems = self._fake_json({"decision": "run", "workbot_id": bot.id, "reply": "실행합니다."})
        with patch("assistant.llm.complete_json", fake):
            sent = await self.client.post(
                "/chat",
                json={"workspace_id": self.workspace.id, "content": "근태 알림 돌려줘"},
                headers=self.headers(self.member),
            )
        self.assertEqual(sent.status_code, 201, sent.json())
        reply = sent.json()["reply"]
        self.assertEqual(reply["decision"], "select")
        self.assertEqual(reply["workbot_id"], bot.id)
        self.assertIsNone(reply["run_id"])
        self.assertIn("만든 사람이나 관리자만", reply["content"])
        self.assertEqual(await sync_to_async(WorkbotRun.objects.count)(), 0)

    async def test_failed_draft_becomes_reply(self):
        broken = {"name": "봇", "database_slug": "없는영역", "schedule": "0 9 * * 1", "spec": {}}
        fake, _systems = self._fake_json({"decision": "draft", "workbot_id": None, "reply": ""}, broken)
        with patch("assistant.llm.complete_json", fake):
            sent = await self.client.post(
                "/chat",
                json={"workspace_id": self.workspace.id, "content": "새 봇 만들어줘"},
                headers=self.headers(),
            )
        self.assertEqual(sent.status_code, 201, sent.json())
        reply = sent.json()["reply"]
        self.assertEqual(reply["decision"], "reply")
        self.assertIn("새 워크봇 초안을 만들지 못했습니다", reply["content"])
        self.assertIsNone(reply["draft"])

    async def test_rejects_empty_message_and_outsider(self):
        empty = await self.client.post(
            "/chat",
            json={"workspace_id": self.workspace.id, "content": "  "},
            headers=self.headers(),
        )
        self.assertEqual(empty.status_code, 400)
        outsider = await self.client.post(
            "/chat",
            json={"workspace_id": self.workspace.id, "content": "안녕"},
            headers=self.headers(self.outsider),
        )
        self.assertEqual(outsider.status_code, 403)
        self.assertEqual(await sync_to_async(WorkbotChatMessage.objects.count)(), 0)


class WorkbotChatHistoryTests(WorkbotChatFixture):
    def _messages(self) -> list[int]:
        ids = []
        for index in range(5):
            role = WorkbotChatMessage.Role.USER if index % 2 == 0 else WorkbotChatMessage.Role.ASSISTANT
            message = WorkbotChatMessage.objects.create(
                user=self.user,
                workspace=self.workspace,
                role=role,
                content=f"메시지 {index}",
            )
            ids.append(message.id)
        WorkbotChatMessage.objects.create(
            user=self.member,
            workspace=self.workspace,
            role=WorkbotChatMessage.Role.USER,
            content="다른 사람 메시지",
        )
        return ids

    async def test_history_pages_from_newest(self):
        ids = await sync_to_async(self._messages)()
        base = f"/chat?workspace_id={self.workspace.id}&limit=2"
        first = await self.client.get(base, headers=self.headers())
        self.assertEqual(first.status_code, 200, first.json())
        self.assertEqual([item["id"] for item in first.json()["messages"]], [ids[4], ids[3]])
        self.assertEqual(first.json()["next_before_id"], ids[3])

        second = await self.client.get(f"{base}&before_id={ids[3]}", headers=self.headers())
        self.assertEqual([item["id"] for item in second.json()["messages"]], [ids[2], ids[1]])
        self.assertEqual(second.json()["next_before_id"], ids[1])

        last = await self.client.get(f"{base}&before_id={ids[1]}", headers=self.headers())
        self.assertEqual([item["id"] for item in last.json()["messages"]], [ids[0]])
        self.assertIsNone(last.json()["next_before_id"])

        everything = await self.client.get("/chat", headers=self.headers())
        self.assertEqual(len(everything.json()["messages"]), 5)

        denied = await self.client.get(f"/chat?workspace_id={self.workspace.id}", headers=self.headers(self.outsider))
        self.assertEqual(denied.status_code, 403)


class WorkbotFollowUpApiTests(WorkbotChatFixture):
    def _run_with_follow_up(self) -> WorkbotRun:
        bot = self._notify_bot()
        purchase = Database.objects.get(workspace=self.workspace, slug="purchase")
        result = build_result(
            "안전재고보다 적은 품목이 1건 있습니다.",
            columns=[{"key": "item", "label": "품목"}],
            items=[{"item": "필터A"}],
            needs_review=True,
            follow_ups=[
                {
                    "label": "발주 요청 만들기",
                    "kind": "create_record",
                    "database_id": purchase.id,
                    "database_slug": "purchase",
                    "title": "필터A 발주 요청",
                    "values": {"quantity": 8},
                    "done": False,
                    "record_id": None,
                }
            ],
        )
        return WorkbotRun.objects.create(
            workbot=bot,
            status=WorkbotRun.Status.SUCCESS,
            summary=result["summary"],
            step_total=4,
            step_index=4,
            step_name="완료",
            result=result,
        )

    async def test_detail_and_follow_up_with_edited_values(self):
        run = await sync_to_async(self._run_with_follow_up)()
        detail = await self.client.get(f"/run/{run.id}", headers=self.headers())
        self.assertEqual(detail.status_code, 200, detail.json())
        self.assertTrue(detail.json()["result"]["needs_review"])
        self.assertFalse(detail.json()["result"]["follow_ups"][0]["done"])

        hidden = await self.client.get(f"/run/{run.id}", headers=self.headers(self.outsider))
        self.assertEqual(hidden.status_code, 403)
        not_manager = await self.client.post(
            f"/run/{run.id}/follow-up/0", json={}, headers=self.headers(self.member)
        )
        self.assertEqual(not_manager.status_code, 403)

        done = await self.client.post(
            f"/run/{run.id}/follow-up/0",
            json={"values": {"quantity": 12}},
            headers=self.headers(),
        )
        self.assertEqual(done.status_code, 200, done.json())
        follow_up = done.json()["result"]["follow_ups"][0]
        self.assertTrue(follow_up["done"])
        record = await sync_to_async(Record.objects.get)(id=follow_up["record_id"])
        values = await sync_to_async(export_values)(record)
        self.assertEqual(float(values["quantity"]), 12)

        again = await self.client.post(f"/run/{run.id}/follow-up/0", json={}, headers=self.headers())
        self.assertEqual(again.status_code, 400)
        missing = await self.client.post(f"/run/{run.id}/follow-up/3", json={}, headers=self.headers())
        self.assertEqual(missing.status_code, 404)

    async def test_old_run_endpoint_keeps_fields_and_adds_progress(self):
        bot = await sync_to_async(self._notify_bot)()
        await sync_to_async(self._waiting_record)()
        ran = await self.client.post(f"/{bot.id}/run", headers=self.headers())
        self.assertEqual(ran.status_code, 200, ran.json())
        body = ran.json()
        for key in ("id", "workbot_id", "status", "summary", "record_ids", "payload", "created_at"):
            self.assertIn(key, body)
        self.assertEqual(body["status"], "success")
        self.assertEqual((body["step_index"], body["step_total"]), (2, 2))
        self.assertEqual(body["result"]["summary"], body["summary"])
