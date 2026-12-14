"""만든 수리내역서를 다시 읽어 입력값과 양식 문구가 그대로인지 확인합니다."""

from docx.document import Document as DocumentObject
from docx.oxml.ns import qn

from estimate.formio import load_document
from repair.content import StatementContent, korean_date, mark_lines, work_lines
from repair.errors import RepairError
from repair.formio import CUSTOMER, DATES, FORM_PATH, HEADER_ROWS, NUMBER, TITLE

_HEADER_PARAGRAPHS = CUSTOMER + 1


def verify_document(source: bytes, expected: StatementContent) -> None:
    document = load_document(source)
    form = load_document(FORM_PATH)
    _check_header(document, expected)
    if _fixed_text(document) != _fixed_text(form):
        raise RepairError("회사 정보나 안내 문구가 양식과 다릅니다.")
    if _images(document) != _images(form):
        raise RepairError("직인이 양식과 다릅니다.")
    if part_rows(document) != _expected_rows(expected):
        raise RepairError("수리 내역 표가 입력한 내용과 다릅니다.")


def header_lines(document: DocumentObject) -> list[str]:
    return [paragraph.text.strip() for paragraph in document.paragraphs[:_HEADER_PARAGRAPHS]]


def part_rows(document: DocumentObject) -> list[tuple[str, ...]]:
    """부품 행마다 (S/N, 병합, 구분, 조치, 교체 여부, 비고)입니다."""
    rows: list[tuple[str, ...]] = []
    for tr in document.tables[0]._tbl.tr_lst[HEADER_ROWS:]:
        cells = tr.tc_lst
        rows.append(
            (_text(cells[0]), cells[0].vMerge or "", *(_text(cell) for cell in cells[1:]))
        )
    return rows


def _check_header(document: DocumentObject, expected: StatementContent) -> None:
    lines = header_lines(document)
    wanted = {
        TITLE: expected.title,
        NUMBER: f"문서번호: {expected.document_no}",
        DATES: (
            f"접수일자: {korean_date(expected.received_on)} /  "
            f"완료일자: {korean_date(expected.completed_on)}"
        ),
        CUSTOMER: f"고객 및 제품 정보 : {expected.customer_line}",
    }
    for index, text in wanted.items():
        if lines[index] != text:
            raise RepairError("머리글이 입력한 내용과 다릅니다.")


def _expected_rows(expected: StatementContent) -> list[tuple[str, ...]]:
    rows: list[tuple[str, ...]] = []
    for device in expected.devices:
        merged = len(device.parts) > 1
        for index, part in enumerate(device.parts):
            first = index == 0
            rows.append(
                (
                    device.serial if first else "",
                    ("restart" if first else "continue") if merged else "",
                    part.name,
                    "\n".join(work_lines(part.work)).strip(),
                    "\n".join(mark_lines(part.action)),
                    part.note,
                )
            )
    return rows


def _fixed_text(document: DocumentObject) -> list[str]:
    heads = [_text(cell) for cell in document.tables[0]._tbl.tr_lst[0].tc_lst]
    return heads + [paragraph.text for paragraph in document.paragraphs[_HEADER_PARAGRAPHS:]]


def _images(document: DocumentObject) -> list[bytes]:
    return [
        document.part.related_parts[blip.get(qn("r:embed"))].blob
        for blip in document.element.body.iter(qn("a:blip"))
    ]


def _text(tc) -> str:
    return "\n".join(paragraph.text for paragraph in tc.p_lst).strip()
