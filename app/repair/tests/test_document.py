import shutil
import unittest
import zipfile
from datetime import datetime
from io import BytesIO
from unittest.mock import patch

from django.test import SimpleTestCase
from docx import Document
from pypdf import PdfReader

from estimate.formio import load_document
from estimate.pdf import render_pdf
from repair.compose import draft_from_instruction, draft_from_payload
from repair.content import build_content
from repair.errors import RepairError
from repair.formio import EXAMPLE_PATH, FORM_PATH
from repair.render import render_document
from repair.schema import DeviceInput, PartInput
from repair.service import build_document
from repair.tests.samples import EXAMPLE_NO, example_draft
from repair.validate import header_lines, part_rows, verify_document


class DocumentTests(SimpleTestCase):
    def test_rendered_document_matches_the_field_example(self):
        document = load_document(build_document(example_draft(), EXAMPLE_NO))
        example = load_document(EXAMPLE_PATH)
        self.assertEqual(header_lines(document), header_lines(example))
        rows = part_rows(document)
        self.assertEqual(len(rows), 12)
        self.assertEqual(rows, part_rows(example))

    def test_form_has_no_embedded_fonts_or_hidden_scan(self):
        for path in (FORM_PATH, EXAMPLE_PATH):
            with zipfile.ZipFile(path) as archive:
                names = archive.namelist()
            self.assertEqual([name for name in names if "fonts/" in name], [])
            self.assertEqual([name for name in names if "media/" in name], ["word/media/image2.jpeg"])
            self.assertNotIn("docProps/custom.xml", names)

    def test_single_device_has_no_merge_and_no_other_count(self):
        draft = example_draft(devices=[DeviceInput(serial="LP1", parts=[PartInput(name="PCB")])])
        document = load_document(build_document(draft))
        self.assertEqual(header_lines(document)[1], "문서번호: 발급 시 부여")
        self.assertTrue(header_lines(document)[3].endswith("SN – LP1"))
        self.assertEqual(
            part_rows(document),
            [("LP1", "", "PCB", "파손품 제거하고\n신규품 교체함", "[○] 교체\n[   ] 수정", "")],
        )

    def test_fix_quantity_and_note(self):
        parts = [
            PartInput(name="하네스", action="수정", work="단자 확인하고\n재압착함"),
            PartInput(name="AC콘센트", qty=2),
            PartInput(name="PCB", qty=2, note="무상"),
        ]
        rows = part_rows(load_document(build_document(example_draft(devices=[DeviceInput(serial="LP1", parts=parts)]))))
        self.assertEqual([row[1] for row in rows], ["restart", "continue", "continue"])
        self.assertEqual(rows[0][3:5], ("단자 확인하고\n재압착함", "[   ] 교체\n[○] 수정"))
        self.assertEqual([row[5] for row in rows], ["", "2개", "무상"])

    def test_many_devices(self):
        devices = [
            DeviceInput(serial=f"LP{n}", parts=[PartInput(name="PCB"), PartInput(name="인버터")])
            for n in range(20)
        ]
        self.assertEqual(len(part_rows(load_document(build_document(example_draft(devices=devices))))), 40)

    def test_invalid_input_is_rejected(self):
        part = PartInput(name="PCB")
        cases = {
            "거래처가 필요합니다.": {"client": " "},
            "완료일자는 접수일자보다 빠를 수 없습니다.": {"completed_on": "2026-08-31"},
            "수리한 장비가 필요합니다.": {"devices": []},
            "LP1의 부품이 필요합니다.": {"devices": [DeviceInput(serial="LP1", parts=[])]},
            "LP1이 두 번": {"devices": [DeviceInput(serial="LP1", parts=[part])] * 2},
            "수량은 1 이상": {"devices": [DeviceInput(serial="LP1", parts=[PartInput(name="PCB", qty=0)])]},
            "수정 조치 내용이 필요": {
                "devices": [DeviceInput(serial="LP1", parts=[PartInput(name="PCB", action="수정")])]
            },
        }
        for message, changes in cases.items():
            with self.subTest(message), self.assertRaisesMessage(RepairError, message):
                build_content(example_draft(**changes))

    def test_tampered_document_is_rejected(self):
        content = build_content(example_draft(), EXAMPLE_NO)
        for edit, message in (
            (lambda doc: setattr(doc.paragraphs[1].runs[1], "text", " 다른 번호"), "머리글이"),
            (lambda doc: setattr(doc.paragraphs[7].runs[0], "text", "무상"), "안내 문구가"),
            (lambda doc: setattr(doc.tables[0].rows[3].cells[1].paragraphs[0].runs[0], "text", "PCB"), "표가"),
        ):
            document = Document(BytesIO(render_document(content)))
            edit(document)
            buffer = BytesIO()
            document.save(buffer)
            with self.subTest(message), self.assertRaisesMessage(RepairError, message):
                verify_document(buffer.getvalue(), content)

    @unittest.skipUnless(shutil.which("soffice"), "LibreOffice가 없습니다")
    def test_pdf_keeps_text_order_and_seal(self):
        draft = example_draft(devices=[DeviceInput(serial="LP1", parts=[PartInput(name="PCB")])])
        pages = PdfReader(BytesIO(render_pdf(build_document(draft, EXAMPLE_NO)))).pages
        text = "".join("".join(page.extract_text().split()) for page in pages)
        self.assertLess(text.index("LP1PCB"), text.index("■수리내역"))
        self.assertIn("케이오시주식회사(815-86-03437)", text)
        self.assertEqual(sum(len(page.images) for page in pages), 1)


class PayloadTests(SimpleTestCase):
    def payload(self, **part) -> dict:
        return {
            "client": "LG유플러스",
            "department": "인천운영팀",
            "received_on": "2026-09-01",
            "completed_on": "2026-09-18",
            "devices": [{"serial": "LP1", "parts": [{"name": "PCB", "action": "교체", **part}]}],
        }

    def test_defaults(self):
        part = draft_from_payload(self.payload(qty=None)).devices[0].parts[0]
        self.assertEqual((part.qty, part.action, part.item_id), (1, "교체", None))

    def test_unknown_action_is_asked_not_guessed(self):
        with self.assertRaisesMessage(RepairError, "교체인지 수정인지"):
            draft_from_payload(self.payload(action=None))

    def test_missing_date_is_named(self):
        with self.assertRaisesMessage(RepairError, "완료일자가 필요합니다."):
            draft_from_payload({**self.payload(), "completed_on": None})

    def test_instruction_tells_the_model_todays_date(self):
        with (
            patch("repair.compose.timezone.now", return_value=datetime(2026, 9, 20, 8, 0)),
            patch("repair.compose.llm.use_model", return_value="gpt-6-luna"),
            patch("repair.compose.llm.complete_json", return_value=self.payload()) as complete_json,
        ):
            draft = draft_from_instruction(object(), "LP1 PCB 교체 수리내역서 작성해줘")
        self.assertIn("오늘은 2026-09-20입니다.", complete_json.call_args.args[0][0]["content"])
        self.assertEqual(draft.devices[0].serial, "LP1")

    def test_empty_instruction_is_rejected(self):
        with self.assertRaisesMessage(RepairError, "지시가 필요합니다."):
            draft_from_instruction(object(), "  ")
