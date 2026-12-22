import json
from datetime import timedelta
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import TestCase, override_settings
from django.utils import timezone
from ninja.errors import HttpError

from assistant import workbot
from assistant.models import Workbot, WorkbotRun
from assistant.workbot import (
    begin_run,
    confirm_run,
    launch_run,
    run_due_workbots,
    run_follow_up,
    run_workbot,
    serialize_run,
    workbot_stats,
)
from notification.models import Notification
from workspace.models import Database, Record, Workspace
from workspace.seed import seed_koc_workspace
from workspace.utils import create_record, export_values

User = get_user_model()


class WorkbotProgressFixture(TestCase):
    def setUp(self):
        cache.clear()
        self.user = User.objects.create_user(
            email="owner@example.com",
            password="password1234!",
            status=User.UserStatusChoice.ACTIVE,
            name="박승원",
        )
        seed_koc_workspace()
        self.workspace = Workspace.objects.get(slug="koc")
        self.purchase = Database.objects.get(workspace=self.workspace, slug="purchase")
        self.hr = Database.objects.get(workspace=self.workspace, slug="hr")

    def _bot(self, spec: dict, **extra) -> Workbot:
        defaults = {
            "workspace": self.workspace,
            "owner": self.user,
            "name": "재고 점검봇",
            "instruction": "안전재고보다 적은 품목을 알려줘",
            "spec": spec,
            "schedule": "0 9 * * 1",
            "enabled": False,
            "database_slug": "purchase",
        }
        defaults.update(extra)
        return Workbot.objects.create(**defaults)

    @staticmethod
    def _agent_spec(**extra) -> dict:
        return {
            "action": "agent",
            "filters": [],
            "notify_user_ids": [],
            "message": "재고 점검",
            "requires_confirmation": False,
            "record": None,
            **extra,
        }

    @staticmethod
    def _notify_spec(*, confirm: bool = False) -> dict:
        return {
            "action": "notify",
            "filters": [{"property": "status", "op": "eq", "value": "대기"}],
            "notify_user_ids": [],
            "message": "미작성 업무가 있습니다",
            "requires_confirmation": confirm,
        }

    def _stock(self, title: str, quantity: int, safety: int) -> int:
        saved = create_record(
            self.user,
            self.purchase.id,
            {"title": title, "values": {"quantity": quantity, "safety_stock": safety}},
            "user",
        )
        return saved["id"]


class WorkbotAgentProgressTests(WorkbotProgressFixture):
    def _inventory_llm(self, bot: Workbot, low_id: int, seen: list[dict]):
        calls = {"n": 0}

        def fake(messages, tools, model=""):
            calls["n"] += 1
            if calls["n"] == 1:
                self.assertIn("follow_ups", messages[0]["content"])
                return {
                    "content": "",
                    "tool_calls": [
                        {"id": "q1", "name": "query_records", "arguments": {"database_slug": "purchase"}}
                    ],
                }
            # 도구를 부른 뒤 다음 모델 호출 시점: 실행 중 단계가 보여야 한다.
            seen.append(serialize_run(WorkbotRun.objects.get(workbot=bot)))
            answer = {
                "summary": "안전재고보다 적은 품목이 1건 있습니다.",
                "columns": [
                    {"key": "item", "label": "품목"},
                    {"key": "stock", "label": "현재고"},
                    {"key": "threshold", "label": "기준 수량"},
                ],
                "items": [{"item": "필터A", "stock": 2, "threshold": 10, "record_id": low_id}],
                "needs_review": True,
                "follow_ups": [
                    {
                        "label": "발주 요청 만들기",
                        "database_slug": "purchase",
                        "title": "필터A 발주 요청",
                        "values": {"quantity": 8, "status": "대기"},
                    },
                    {"label": "없는 속성", "database_slug": "purchase", "title": "x", "values": {"nope": 1}},
                    {"label": "봇이 못 여는 영역", "database_slug": "hr", "title": "y", "values": {}},
                ],
            }
            return {"content": json.dumps(answer, ensure_ascii=False), "tool_calls": []}

        return fake

    def test_agent_run_reports_steps_and_structured_result(self):
        low_id = self._stock("필터A", 2, 10)
        self._stock("필터B", 30, 10)
        bot = self._bot(self._agent_spec())
        seen: list[dict] = []
        with patch("assistant.workbot_agent.llm.complete", self._inventory_llm(bot, low_id, seen)):
            run = run_workbot(bot, self.user)

        self.assertEqual(len(seen), 1)
        self.assertEqual(seen[0]["status"], "running")
        self.assertEqual(seen[0]["step_total"], 4)
        self.assertEqual(seen[0]["step_index"], 2)
        self.assertEqual(seen[0]["step_name"], "레코드 조회")

        self.assertEqual(run.status, WorkbotRun.Status.SUCCESS, run.summary)
        data = serialize_run(run)
        self.assertEqual((data["step_index"], data["step_total"], data["step_name"]), (4, 4, "완료"))
        result = data["result"]
        self.assertEqual(result["summary"], "안전재고보다 적은 품목이 1건 있습니다.")
        self.assertEqual(data["summary"], result["summary"])
        self.assertEqual([column["label"] for column in result["columns"]], ["품목", "현재고", "기준 수량"])
        self.assertEqual(
            result["items"],
            [{"item": "필터A", "stock": 2, "threshold": 10, "record_id": low_id}],
        )
        self.assertTrue(result["needs_review"])
        self.assertEqual(len(result["follow_ups"]), 1)
        follow_up = result["follow_ups"][0]
        self.assertEqual(follow_up["label"], "발주 요청 만들기")
        self.assertEqual(follow_up["database_id"], self.purchase.id)
        self.assertEqual(follow_up["database_slug"], "purchase")
        self.assertEqual(follow_up["title"], "필터A 발주 요청")
        self.assertEqual(follow_up["values"]["quantity"], 8)
        self.assertFalse(follow_up["done"])
        self.assertIsNone(follow_up["record_id"])
        note = Notification.objects.get(user=self.user)
        self.assertEqual(note.message, "재고 점검: 안전재고보다 적은 품목이 1건 있습니다.")
        self.assertIsNone(cache.get(workbot._progress_key(run.id)))

        done = run_follow_up(self.user, run.id, 0, {})
        created = done["result"]["follow_ups"][0]
        self.assertTrue(created["done"])
        record = Record.objects.get(id=created["record_id"])
        self.assertEqual(record.title, "필터A 발주 요청")
        self.assertEqual(float(export_values(record)["quantity"]), 8)
        with self.assertRaises(HttpError) as again:
            run_follow_up(self.user, run.id, 0, {})
        self.assertEqual(again.exception.status_code, 400)
        with self.assertRaises(HttpError) as missing:
            run_follow_up(self.user, run.id, 3, {})
        self.assertEqual(missing.exception.status_code, 404)
        self.assertEqual(Record.objects.filter(title="필터A 발주 요청").count(), 1)

    def test_plain_text_answer_still_becomes_summary(self):
        bot = self._bot(self._agent_spec())
        with patch(
            "assistant.workbot_agent.llm.complete",
            return_value={"content": "확인할 품목이 없습니다.", "tool_calls": []},
        ):
            run = run_workbot(bot, self.user)
        result = serialize_run(run)["result"]
        self.assertEqual(run.summary, "확인할 품목이 없습니다.")
        self.assertEqual(result["summary"], "확인할 품목이 없습니다.")
        self.assertEqual((result["items"], result["follow_ups"]), ([], []))
        self.assertFalse(result["needs_review"])

    def test_failed_run_keeps_the_step_it_failed_at(self):
        bot = self._bot(self._agent_spec())
        with patch("assistant.workbot_agent.llm.complete", side_effect=RuntimeError("boom")):
            run = run_workbot(bot, self.user)
        run.refresh_from_db()
        self.assertEqual(run.status, WorkbotRun.Status.FAILED)
        self.assertEqual((run.step_index, run.step_total, run.step_name), (2, 4, "자료 조회·작성"))
        self.assertEqual(WorkbotRun.objects.filter(workbot=bot).count(), 1)
        result = serialize_run(run)["result"]
        self.assertEqual((result["summary"], result["items"]), ("", []))
        self.assertFalse(result["needs_review"])


class WorkbotRecordResultTests(WorkbotProgressFixture):
    def _waiting_hr_record(self) -> int:
        saved = create_record(
            self.user,
            self.hr.id,
            {"title": "미작성", "values": {"status": "대기"}},
            "user",
        )
        return saved["id"]

    def test_notify_result_lists_matching_records(self):
        record_id = self._waiting_hr_record()
        bot = self._bot(self._notify_spec(), name="근태 마감 알림봇", database_slug="hr")
        run = run_workbot(bot, self.user)
        data = serialize_run(run)
        self.assertEqual(run.status, WorkbotRun.Status.SUCCESS, run.summary)
        self.assertEqual((data["step_index"], data["step_total"], data["step_name"]), (2, 2, "완료"))
        result = data["result"]
        self.assertEqual(result["columns"], [{"key": "title", "label": "제목"}, {"key": "status", "label": "상태"}])
        self.assertEqual(result["items"], [{"record_id": record_id, "title": "미작성", "status": "대기"}])
        self.assertEqual(result["summary"], "미작성 업무가 있습니다 (1건)")
        self.assertFalse(result["needs_review"])

    def test_waiting_run_needs_review_until_confirmed(self):
        self._waiting_hr_record()
        bot = self._bot(self._notify_spec(confirm=True), database_slug="hr")
        run = run_workbot(bot, self.user)
        data = serialize_run(run)
        self.assertEqual(run.status, WorkbotRun.Status.WAITING)
        self.assertEqual(data["step_name"], "확인 대기")
        self.assertTrue(data["result"]["needs_review"])

        confirmed = confirm_run(self.user, run.id)
        self.assertEqual(confirmed["status"], "success")
        self.assertEqual(confirmed["step_name"], "완료")
        self.assertFalse(confirmed["result"]["needs_review"])

    def test_confirmed_create_record_result_points_to_record(self):
        spec = {
            "action": "create_record",
            "filters": [],
            "requires_confirmation": True,
            "record": {"title": "발주 점검표", "values": {}},
        }
        bot = self._bot(spec)
        run = run_workbot(bot, self.user)
        self.assertEqual(serialize_run(run)["result"]["items"], [{"title": "발주 점검표"}])

        confirmed = confirm_run(self.user, run.id)
        record = Record.objects.get(title="발주 점검표")
        self.assertEqual(confirmed["result"]["items"], [{"title": "발주 점검표", "record_id": record.id}])
        self.assertEqual(confirmed["result"]["columns"], [{"key": "title", "label": "품목"}])


class WorkbotRunningStateTests(WorkbotProgressFixture):
    def test_running_run_reads_live_step_from_cache(self):
        bot = self._bot(self._agent_spec())
        run = begin_run(bot)
        data = serialize_run(run)
        self.assertEqual(data["status"], "running")
        self.assertEqual((data["step_index"], data["step_total"], data["step_name"]), (0, 4, "실행 준비"))

        cache.set(workbot._progress_key(run.id), {"step_index": 2, "step_name": "웹 검색"})
        data = serialize_run(run)
        self.assertEqual((data["step_index"], data["step_name"]), (2, "웹 검색"))
        self.assertEqual(workbot_stats(self.user)["month_run_count"], 0)

    def test_stale_running_runs_close_on_scheduler_tick(self):
        bot = self._bot(self._agent_spec())
        stale = begin_run(bot)
        WorkbotRun.objects.filter(id=stale.id).update(created_at=timezone.now() - timedelta(hours=2))
        fresh = begin_run(bot)

        run_due_workbots()
        stale.refresh_from_db()
        fresh.refresh_from_db()
        self.assertEqual(stale.status, WorkbotRun.Status.FAILED)
        self.assertEqual(stale.summary, "실행이 중단되었습니다.")
        self.assertEqual(fresh.status, WorkbotRun.Status.RUNNING)

    @override_settings(WORKBOT_RUN_IN_BACKGROUND=True)
    def test_launch_starts_thread_after_commit(self):
        bot = self._bot(self._agent_spec())
        run = begin_run(bot)
        with (
            patch("assistant.workbot.threading.Thread") as thread_cls,
            self.captureOnCommitCallbacks(execute=True) as callbacks,
        ):
            launch_run(bot, self.user, run, "user")
            thread_cls.assert_not_called()
        self.assertEqual(len(callbacks), 1)
        thread_cls.assert_called_once()
        self.assertIs(thread_cls.call_args.kwargs["target"], workbot._run_in_thread)
        self.assertEqual(thread_cls.call_args.kwargs["args"], (bot.id, run.id, self.user.id, "user"))
        thread_cls.return_value.start.assert_called_once()
        run.refresh_from_db()
        self.assertEqual(run.status, WorkbotRun.Status.RUNNING)
