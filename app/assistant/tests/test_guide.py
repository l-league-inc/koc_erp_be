from typing import Any
from unittest.mock import patch

from asgiref.sync import sync_to_async
from django.conf import settings
from django.contrib.auth import get_user_model
from django.test import SimpleTestCase, TestCase
from ninja.testing import TestAsyncClient

from assistant import guide
from assistant.agent import _TOOLS
from assistant.api import agent_router
from assistant.models import AgentSession, ProposedAction
from user.utils import get_access_token
from workspace.seed import seed_koc_workspace

User = get_user_model()


def _record_draft(slug: str, title: str, values: dict[str, Any]) -> ProposedAction:
    return ProposedAction(
        kind=ProposedAction.Kind.CREATE_RECORD,
        payload={"database_slug": slug, "title": title, "values": values},
    )


class GuideResolveTests(SimpleTestCase):
    def test_tool_is_offered_to_the_model(self):
        names = {tool["function"]["name"] for tool in _TOOLS}
        self.assertIn(guide.TOOL_NAME, names)

    def test_report_replaces_previous_state(self):
        previous = guide.GuideState(skill="estimate", collected={"client": "A"}, asking=["contact"])
        turn = guide.GuideTurn()
        turn.report(
            {
                "skill": "estimate",
                "collected": {"client": "LG유플러스", "product_name": "ESLP-440P", "contact": ""},
                "asking": ["labor_level", "labor_hours", "labor_level", " "],
            }
        )
        state = guide.resolve(previous, turn, [])
        self.assertEqual(state.skill, "estimate")
        self.assertEqual(state.collected, {"client": "LG유플러스", "product_name": "ESLP-440P"})
        self.assertEqual(state.asking, ["labor_level", "labor_hours"])

    def test_without_report_skill_and_values_carry_but_asking_clears(self):
        previous = guide.GuideState(skill="travel", collected={"destination": "부산"}, asking=["period"])
        state = guide.resolve(previous, guide.GuideTurn(), [])
        self.assertEqual(
            state.as_dict(),
            {"skill": "travel", "collected": {"destination": "부산"}, "asking": []},
        )

    def test_viewing_another_bundled_skill_starts_fresh(self):
        previous = guide.GuideState(skill="travel", collected={"destination": "부산"})
        turn = guide.GuideTurn()
        turn.viewed("after_service")
        state = guide.resolve(previous, turn, [])
        self.assertEqual(state.as_dict(), {"skill": "after_service", "collected": {}, "asking": []})

    def test_workspace_skill_or_empty_report_is_null(self):
        turn = guide.GuideTurn()
        turn.viewed("my_custom_skill")
        self.assertIsNone(guide.resolve(guide.GuideState(), turn, []).skill)
        turn = guide.GuideTurn()
        turn.report({"skill": "", "collected": {"x": 1}, "asking": ["y"]})
        state = guide.resolve(guide.GuideState(skill="quote", collected={"total": 1}), turn, [])
        self.assertEqual(state.as_dict(), {"skill": None, "collected": {}, "asking": []})

    def test_draft_fills_missing_keys_without_overwriting_names(self):
        turn = guide.GuideTurn()
        turn.report({"skill": "quote", "collected": {"client": "LG유플러스"}, "asking": []})
        draft = _record_draft("quotes", "LG 견적", {"client": [12], "total": 260000})
        state = guide.resolve(guide.GuideState(), turn, [draft])
        self.assertEqual(
            state.collected,
            {"client": "LG유플러스", "total": 260000, "title": "LG 견적"},
        )

    def test_draft_sets_skill_when_model_did_not_report(self):
        draft = _record_draft("trip", "부산", {"destination": "부산"})
        state = guide.resolve(guide.GuideState(), guide.GuideTurn(), [draft])
        self.assertEqual(state.skill, "travel")
        self.assertEqual(state.collected, {"destination": "부산", "title": "부산"})

    def test_draft_of_another_skill_is_ignored(self):
        previous = guide.GuideState(skill="estimate", collected={"client": "A"})
        draft = _record_draft("trip", "부산", {"destination": "부산"})
        state = guide.resolve(previous, guide.GuideTurn(), [draft])
        self.assertEqual(state.collected, {"client": "A"})

    def test_malformed_report_is_empty(self):
        turn = guide.GuideTurn()
        turn.report({"skill": "estimate", "collected": ["bad"], "asking": "client"})
        state = guide.resolve(guide.GuideState(), turn, [])
        self.assertEqual(state.as_dict(), {"skill": "estimate", "collected": {}, "asking": []})


def _estimate_report(devices: list[dict[str, Any]], asking: list[str]) -> dict[str, Any]:
    return {
        "skill": "estimate",
        "collected": {"client": "LG유플러스", "product_name": "ESLP-440P", "devices": devices},
        "asking": asking,
    }


class GuideApiTests(TestCase):
    def setUp(self):
        self.client = TestAsyncClient(agent_router)
        self.user = User.objects.create_user(
            email="owner@example.com",
            password="password1234!",
            status=User.UserStatusChoice.ACTIVE,
        )
        seed_koc_workspace()

    def headers(self) -> dict[str, str]:
        token, _expires = get_access_token({"user_id": self.user.id, "env": settings.DJANGO_ENV_NAME})
        return {"Authorization": f"Bearer {token}"}

    async def _session_id(self) -> int:
        from workspace.api import router as workspace_router

        listed = await TestAsyncClient(workspace_router).get("/", headers=self.headers())
        created = await self.client.post(
            "/session",
            json={"workspace_id": listed.json()[0]["id"]},
            headers=self.headers(),
        )
        self.assertEqual(created.status_code, 201, created.json())
        return created.json()["id"]

    async def _send(self, session_id: int, content: str, fake) -> dict[str, Any]:
        with patch("assistant.agent.llm.complete", fake):
            sent = await self.client.post(
                f"/session/{session_id}/message",
                json={"content": content},
                headers=self.headers(),
            )
        self.assertEqual(sent.status_code, 200, sent.json())
        return sent.json()

    async def test_new_session_detail_has_empty_guide(self):
        session_id = await self._session_id()
        detail = await self.client.get(f"/session/{session_id}", headers=self.headers())
        self.assertEqual(detail.status_code, 200, detail.json())
        self.assertIsNone(detail.json()["skill"])
        self.assertEqual(detail.json()["collected"], {})
        self.assertEqual(detail.json()["asking"], [])

    async def test_each_reply_carries_guide_and_detail_restores_it(self):
        session_id = await self._session_id()
        part = {"part_name": "배터리", "part_qty": 1, "part_unit_price": 260000}
        calls: list[str] = []

        def first_turn(messages, tools, model=None):
            calls.append("first")
            if any(item.get("role") == "tool" for item in messages):
                return {"content": "공임 등급과 작업 시간을 알려 주세요.", "tool_calls": []}
            return {
                "content": "",
                "tool_calls": [
                    {"id": "c1", "name": "view_skill", "arguments": {"name": "estimate"}},
                    {
                        "id": "c2",
                        "name": "update_guide",
                        "arguments": _estimate_report([part], ["labor_level", "labor_hours"]),
                    },
                ],
            }

        body = await self._send(session_id, "견적서 작성해줘. LG유플러스, ESLP-440P 배터리 1개 26만원", first_turn)
        self.assertEqual(body["skill"], "estimate")
        self.assertEqual(body["collected"]["client"], "LG유플러스")
        self.assertEqual(body["asking"], ["labor_level", "labor_hours"])
        self.assertEqual(calls.count("first"), 2)

        labored = {**part, "labor_level": "상", "labor_hours": 3}

        def second_turn(messages, tools, model=None):
            calls.append("second")
            self.assertIn("직전 가이드 상태", messages[0]["content"])
            return {
                "content": "작업시간 단가를 알려 주세요.",
                "tool_calls": [
                    {
                        "id": "c3",
                        "name": "update_guide",
                        "arguments": _estimate_report([labored], ["labor_unit_price"]),
                    }
                ],
            }

        body = await self._send(session_id, "공임은 상, 3시간이야", second_turn)
        self.assertEqual(body["message"]["content"], "작업시간 단가를 알려 주세요.")
        self.assertEqual(body["asking"], ["labor_unit_price"])
        self.assertEqual(body["collected"]["devices"][0]["labor_hours"], 3)
        # 답변과 가이드 보고가 함께 오면 모델을 한 번만 부릅니다.
        self.assertEqual(calls.count("second"), 1)

        detail = await self.client.get(f"/session/{session_id}", headers=self.headers())
        self.assertEqual(detail.status_code, 200, detail.json())
        self.assertEqual(detail.json()["skill"], "estimate")
        self.assertEqual(detail.json()["asking"], ["labor_unit_price"])
        self.assertEqual(detail.json()["collected"]["devices"][0]["labor_level"], "상")

        def plain_turn(messages, tools, model=None):
            return {"content": "네, 확인했습니다.", "tool_calls": []}

        body = await self._send(session_id, "잠깐만", plain_turn)
        self.assertEqual(body["skill"], "estimate")
        self.assertEqual(body["asking"], [])
        self.assertEqual(body["collected"]["client"], "LG유플러스")
        stored = await sync_to_async(AgentSession.objects.get)(id=session_id)
        self.assertEqual(stored.guide_skill, "estimate")
        self.assertEqual(stored.guide_asking, [])
