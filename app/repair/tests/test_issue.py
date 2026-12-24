import threading
import uuid
from decimal import Decimal
from unittest.mock import patch

from asgiref.sync import sync_to_async
from django.conf import settings
from django.contrib.auth import get_user_model
from django.db import connection
from django.test import TestCase, TransactionTestCase
from ninja.errors import HttpError
from ninja.testing import TestAsyncClient

from repair import service
from repair.api import router
from repair.errors import RepairError
from repair.models import RepairStatement, RepairStockMovement
from repair.schema import DeviceInput, PartInput, RepairIssueSchema
from repair.stock import StockShortage, resolve_items, stock_lines
from repair.tests.samples import example_draft
from user.utils import get_access_token
from workspace.models import Database, Property, Record, RecordActivity, Workspace, WorkspaceMember
from workspace.pages import seed_koc_pages
from workspace.utils import create_record, export_values, update_record

User = get_user_model()
USER = RecordActivity.Source.USER
STOCK = {
    "배터리팩(BMS포함)": 31,
    "전면 판넬": 52,
    "인버터": 28,
    "220V 콘센트": 186,
    "AC콘센트": None,
    "PCB": 5,
}
AFTER_SERVICE = {
    "source_no": Property.Type.TEXT,
    "serial_no": Property.Type.TEXT,
    "unit_count": Property.Type.NUMBER,
    "completed_on": Property.Type.DATE,
    "result": Property.Type.TEXT,
    "body": Property.Type.TEXT,
}


class RepairFixture:
    def setUp(self):
        self.owner = self.user("ceo@example.com")
        self.member = self.user("member@example.com")
        self.other = self.user("other@example.com")
        self.outsider = self.user("outsider@example.com")
        self.workspace = Workspace.objects.create(name="KOC", slug="koc-repair")
        for user, role in (
            (self.owner, WorkspaceMember.Role.OWNER),
            (self.member, WorkspaceMember.Role.MEMBER),
            (self.other, WorkspaceMember.Role.MEMBER),
        ):
            WorkspaceMember.objects.create(workspace=self.workspace, user=user, role=role)
        self.inventory = self.database("inventory", {"quantity": Property.Type.NUMBER})
        self.after_service = self.database("after_service", AFTER_SERVICE)
        self.items = {
            title: self.record(self.inventory, title, {"quantity": quantity} if quantity is not None else {})
            for title, quantity in STOCK.items()
        }

    def user(self, email: str):
        return User.objects.create_user(
            email=email, password="password1234!", status=User.UserStatusChoice.ACTIVE, name=email[:3]
        )

    def database(self, slug: str, columns: dict) -> Database:
        database = Database.objects.create(workspace=self.workspace, name=slug, slug=slug)
        Property.objects.create(database=database, name="이름", slug="title", type=Property.Type.TITLE)
        for name, kind in columns.items():
            Property.objects.create(database=database, name=name, slug=name, type=kind)
        return database

    def record(self, database: Database, title: str, values: dict) -> int:
        return create_record(self.owner, database.id, {"title": title, "values": values}, USER)["id"]

    def values(self, record_id: int) -> dict:
        return export_values(Record.objects.get(id=record_id))

    def quantity(self, title: str) -> str | None:
        return self.values(self.items[title]).get("quantity")

    def payload(self, draft=None, **changes) -> RepairIssueSchema:
        return RepairIssueSchema(
            **{
                "workspace_id": self.workspace.id,
                "request_id": uuid.uuid4().hex,
                "draft": draft or example_draft(),
                **changes,
            }
        )

    def one(self, *parts: PartInput, **changes):
        return example_draft(devices=[DeviceInput(serial="LP1", parts=list(parts))], **changes)

    def issue(self, draft=None, user=None, **changes) -> RepairStatement:
        return service.issue(user or self.member, self.payload(draft, **changes), USER)


class IssueTests(RepairFixture, TestCase):
    def test_example_deducts_replaced_parts(self):
        statement = self.issue()
        self.assertEqual(statement.document_no, "ESLP440P AS-2026-09-001")
        self.assertEqual(self.quantity("배터리팩(BMS포함)"), "28")
        self.assertEqual(self.quantity("전면 판넬"), "48")
        self.assertEqual(self.quantity("인버터"), "27")
        self.assertEqual(self.quantity("220V 콘센트"), "182")
        self.assertIsNone(self.quantity("AC콘센트"))
        self.assertEqual(self.quantity("PCB"), "5")
        self.assertEqual(sum(move.deducted for move in statement.movements.all()), Decimal(12))
        activity = RecordActivity.objects.filter(record_id=self.items["인버터"]).order_by("-id").first()
        self.assertEqual(activity.actor, self.member)

    def test_preview_changes_nothing(self):
        result = service.preview(self.member, self.workspace.id, example_draft())
        stock = {line["item_title"]: line for line in result["stock"]}
        self.assertEqual(stock["전면 판넬"]["current"], 52)
        self.assertEqual(stock["전면 판넬"]["remaining"], 48)
        self.assertEqual(result["unmatched"], [])
        self.assertEqual(self.quantity("전면 판넬"), "52")
        self.assertFalse(RepairStatement.objects.exists())

    def test_fixed_part_is_not_deducted(self):
        statement = self.issue(
            self.one(
                PartInput(name="PCB", action="수정", work="납땜 보수함", item_id=self.items["PCB"]),
                PartInput(name="인버터", qty=2),
            )
        )
        self.assertEqual(self.quantity("PCB"), "5")
        self.assertEqual(self.quantity("인버터"), "26")
        self.assertEqual(statement.movements.count(), 1)

    def test_same_request_deducts_once(self):
        payload = self.payload()
        first = service.issue(self.member, payload, USER)
        second = service.issue(self.member, payload, USER)
        self.assertEqual(first.id, second.id)
        self.assertEqual(self.quantity("인버터"), "27")
        changed = self.payload(self.one(PartInput(name="PCB")), request_id=payload.request_id)
        with self.assertRaises(HttpError) as caught:
            service.issue(self.member, changed, USER)
        self.assertEqual(caught.exception.status_code, 409)
        self.assertEqual(self.quantity("PCB"), "5")

    def test_shortage_stops_then_deducts_to_zero_when_allowed(self):
        draft = self.one(PartInput(name="PCB", qty=7), PartInput(name="인버터"))
        with self.assertRaises(StockShortage) as caught:
            self.issue(draft)
        self.assertIn("PCB 필요 7, 현재고 5", str(caught.exception))
        self.assertEqual((self.quantity("PCB"), self.quantity("인버터")), ("5", "28"))
        self.assertFalse(RepairStatement.objects.exists())

        statement = self.issue(draft, allow_shortage=True)
        self.assertEqual((self.quantity("PCB"), self.quantity("인버터")), ("0", "27"))
        move = statement.movements.get(item_title="PCB")
        self.assertEqual((move.required, move.deducted, move.shortage), (7, 5, 2))
        service.cancel(self.member, statement.id, USER)
        self.assertEqual((self.quantity("PCB"), self.quantity("인버터")), ("5", "28"))

    def test_blank_stock_stays_blank(self):
        draft = self.one(PartInput(name="AC콘센트", item_id=self.items["AC콘센트"]))
        with self.assertRaisesMessage(StockShortage, "현재고 미입력"):
            self.issue(draft)
        statement = self.issue(draft, allow_shortage=True)
        self.assertIsNone(self.quantity("AC콘센트"))
        self.assertEqual(statement.movements.get().shortage, 1)
        service.cancel(self.member, statement.id, USER)
        self.assertIsNone(self.quantity("AC콘센트"))

    def test_accepted_shortage_does_not_cover_a_larger_one(self):
        payload = self.payload(self.one(PartInput(name="PCB", qty=7)))
        update_record(self.owner, self.items["PCB"], {"values": {"quantity": 1}}, USER)
        with self.assertRaises(StockShortage):
            service.issue(self.member, payload, USER, accepted={self.items["PCB"]: 2.0})
        service.issue(self.member, payload, USER, accepted={self.items["PCB"]: 6.0})
        self.assertEqual(self.quantity("PCB"), "0")

    def test_unmatched_part_is_not_guessed(self):
        with self.assertRaisesMessage(RepairError, "LP1 하네스"):
            self.issue(self.one(PartInput(name="하네스")))
        self.record(self.inventory, "P C B", {"quantity": 3})
        with self.assertRaisesMessage(RepairError, "LP1 PCB"):
            self.issue(self.one(PartInput(name="PCB")))

    def test_item_from_another_database_is_rejected(self):
        foreign = self.record(self.after_service, "접수", {})
        with self.assertRaisesMessage(RepairError, "재고 품목을 찾을 수 없습니다."):
            self.issue(self.one(PartInput(name="PCB", item_id=foreign)))

    def test_failure_rolls_everything_back(self):
        with patch("repair.service._write_after_service", side_effect=RuntimeError):
            with self.assertRaises(RuntimeError):
                self.issue(after_service_id=self.record(self.after_service, "접수", {}))
        self.assertEqual(self.quantity("인버터"), "28")
        self.assertFalse(RepairStatement.objects.exists())
        self.assertFalse(RepairStockMovement.objects.exists())

    def test_number_follows_ledger_and_skips_cancelled(self):
        self.record(self.after_service, "지난 A/S", {"source_no": "LP2201105 AS-2026-09-004"})
        draft = self.one(PartInput(name="PCB"))
        first = self.issue(draft)
        self.assertEqual(first.document_no, "ESLP440P AS-2026-09-005")
        service.cancel(self.member, first.id, USER)
        self.assertEqual(self.issue(draft).document_no, "ESLP440P AS-2026-09-006")
        october = self.one(PartInput(name="PCB"), completed_on="2026-10-02", product_code="K500")
        self.assertEqual(self.issue(october).document_no, "K500 AS-2026-10-001")

    def test_after_service_is_written_and_restored(self):
        record_id = self.record(self.after_service, "인천 접수", {"body": "접수 내용", "unit_count": 9})
        draft = self.one(PartInput(name="베터리"), PartInput(name="PCB", action="수정", work="보수함"))
        statement = self.issue(draft, after_service_id=record_id)
        values = self.values(record_id)
        self.assertEqual(values["source_no"], statement.document_no)
        self.assertEqual(values["serial_no"], "LP1")
        self.assertEqual(values["unit_count"], "1")
        self.assertTrue(values["completed_on"].startswith("2026-09-18"))
        self.assertEqual(values["result"], "LP1: 베터리 교체, PCB 수정")
        self.assertEqual(values["body"], "접수 내용")

        update_record(self.owner, record_id, {"values": {"result": "직접 고침"}}, USER)
        service.cancel(self.member, statement.id, USER)
        values = self.values(record_id)
        self.assertEqual(values["unit_count"], "9")
        self.assertFalse(values.get("source_no"))
        self.assertEqual(values["result"], "직접 고침")

    def test_cancel_adds_back_to_the_current_quantity(self):
        statement = self.issue()
        update_record(self.owner, self.items["인버터"], {"values": {"quantity": 100}}, USER)
        service.cancel(self.owner, statement.id, USER)
        self.assertEqual(self.quantity("인버터"), "101")
        self.assertEqual(self.quantity("전면 판넬"), "52")
        with self.assertRaises(HttpError) as caught:
            service.cancel(self.owner, statement.id, USER)
        self.assertEqual(caught.exception.status_code, 409)
        self.assertEqual(self.quantity("인버터"), "101")

    def test_permissions(self):
        statement = self.issue()
        for user, action in (
            (self.other, lambda user: service.cancel(user, statement.id, USER)),
            (self.outsider, lambda user: service.cancel(user, statement.id, USER)),
            (self.outsider, lambda user: service.issue(user, self.payload(), USER)),
            (self.outsider, lambda user: service.preview(user, self.workspace.id, example_draft())),
            (self.outsider, lambda user: service.list_statements(user, self.workspace.id)),
        ):
            with self.assertRaises(HttpError) as caught:
                action(user)
            self.assertEqual(caught.exception.status_code, 403)
        Database.objects.filter(id=self.inventory.id).update(access=Database.Access.ADMIN)
        with self.assertRaises(HttpError) as caught:
            self.issue()
        self.assertEqual(caught.exception.status_code, 403)
        self.assertEqual(RepairStatement.objects.count(), 1)


class SeededInventoryTests(TestCase):
    def test_example_parts_match_the_seeded_items(self):
        User.objects.create_user(
            email="ceo@example.com", password="password1234!", status=User.UserStatusChoice.ACTIVE
        )
        seed_koc_pages()
        workspace = Workspace.objects.get(slug="koc")
        draft, unmatched = resolve_items(workspace.id, example_draft())
        self.assertEqual(unmatched, [])
        lines = {line.item_title: (line.required, line.current) for line in stock_lines(draft)}
        self.assertEqual(
            lines,
            {
                "배터리팩(BMS포함)": (3, 31),
                "전면 판넬": (4, 52),
                "인버터": (1, 28),
                "220V 콘센트": (4, 186),
            },
        )


class ApiTests(RepairFixture, TestCase):
    def setUp(self):
        super().setUp()
        self.client = TestAsyncClient(router)

    def headers(self, user) -> dict[str, str]:
        token, _expires = get_access_token({"user_id": user.id, "env": settings.DJANGO_ENV_NAME})
        return {"Authorization": f"Bearer {token}"}

    async def post(self, path: str, body: dict, user=None):
        return await self.client.post(path, json=body, headers=self.headers(user or self.member))

    async def test_issue_flow(self):
        draft = example_draft().model_dump(mode="json")
        preview = await self.post("/documents/json", {"workspace_id": self.workspace.id, "draft": draft})
        self.assertEqual(preview.status_code, 200, preview.content)
        draft = preview.json()["draft"]
        self.assertEqual(draft["devices"][2]["parts"][0]["item_id"], self.items["220V 콘센트"])

        body = {"workspace_id": self.workspace.id, "request_id": uuid.uuid4().hex, "draft": draft}
        issued = await self.post("/statements", body)
        self.assertEqual(issued.status_code, 200, issued.content)
        statement = issued.json()
        self.assertEqual(statement["status"], "issued")
        self.assertEqual(statement["issued_by_name"], "mem")
        self.assertEqual(sum(move["deducted"] for move in statement["movements"]), 12)

        listed = await self.client.get(
            f"/statements?workspace_id={self.workspace.id}", headers=self.headers(self.other)
        )
        self.assertEqual(listed.json()["count"], 1)
        self.assertEqual(listed.json()["data"][0]["document_no"], statement["document_no"])
        path = f"/statements/{statement['id']}"
        docx = await self.client.get(f"{path}/docx", headers=self.headers(self.member))
        self.assertTrue(docx.content.startswith(b"PK"))

        cancelled = await self.post(f"{path}/cancel", {})
        self.assertEqual(cancelled.json()["status"], "cancelled")
        docx = await self.client.get(f"{path}/docx", headers=self.headers(self.member))
        self.assertEqual(docx.status_code, 409)

    async def test_preview_from_instruction(self):
        parsed = example_draft().model_dump(mode="json")
        with patch("repair.compose.llm.complete_json", return_value=parsed):
            preview = await self.post(
                "/documents/from-instruction/json",
                {"workspace_id": self.workspace.id, "instruction": "인천운영팀 수리내역서 작성해줘"},
            )
        self.assertEqual(preview.status_code, 200, preview.content)
        self.assertEqual(preview.json()["draft"]["department"], "인천운영팀")
        self.assertEqual(preview.json()["unmatched"], [])

    async def test_shortage_lists_items(self):
        draft = self.one(PartInput(name="PCB", qty=7)).model_dump(mode="json")
        body = {"workspace_id": self.workspace.id, "request_id": uuid.uuid4().hex, "draft": draft}
        response = await self.post("/statements", body)
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.json()["shortages"][0]["shortage"], 2)
        response = await self.post("/statements", {**body, "allow_shortage": True})
        self.assertEqual(response.status_code, 200, response.content)

    async def test_send_attaches_issued_pdf(self):
        statement = await sync_to_async(self.issue)()
        result = {"sender": "a@b.c", "to": ["x@y.z"], "cc": [], "bcc": [], "subject": "수리내역서"}
        with (
            patch("repair.service.convert_pdf", return_value=b"%PDF"),
            patch("mail.service.send_message", return_value=result) as sent,
        ):
            response = await self.post(
                f"/statements/{statement.id}/send", {"to": ["x@y.z"], "send_as": "representative"}
            )
        self.assertEqual(response.status_code, 200, response.content)
        filename, content, _mime = sent.call_args.kwargs["attachments"][0]
        self.assertEqual(filename, "수리내역서_LG유플러스_인천운영팀_ESLP440P AS-2026-09-001.pdf")
        self.assertEqual(content, b"%PDF")
        self.assertEqual(sent.call_args.kwargs["send_as"], "representative")
        self.assertEqual(sent.call_args.kwargs["workspace_id"], self.workspace.id)


class ConcurrentIssueTests(RepairFixture, TransactionTestCase):
    def test_parallel_issues_keep_numbers_and_stock(self):
        errors: list[BaseException] = []
        shared = self.payload(self.one(PartInput(name="PCB")))
        payloads = [self.payload(self.one(PartInput(name="인버터"))) for _ in range(4)] + [shared, shared]
        barrier = threading.Barrier(len(payloads))

        def run(payload):
            try:
                barrier.wait()
                service.issue(self.member, payload, USER)
            except BaseException as exc:  # 스레드 안의 실패를 본문으로 넘깁니다.
                errors.append(exc)
            finally:
                connection.close()

        threads = [threading.Thread(target=run, args=(payload,)) for payload in payloads]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(errors, [])
        self.assertEqual((self.quantity("인버터"), self.quantity("PCB")), ("24", "4"))
        numbers = sorted(RepairStatement.objects.values_list("document_no", flat=True))
        self.assertEqual(numbers, [f"ESLP440P AS-2026-09-{n:03d}" for n in range(1, 6)])
