"""수리내역서 양식 파일의 자리와 견본 행입니다."""

from copy import deepcopy
from pathlib import Path

from docx.document import Document as DocumentObject
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.table import Table

FORM_PATH = Path(__file__).resolve().parent / "repair_statement_form.docx"
EXAMPLE_PATH = Path(__file__).resolve().parent / "repair_statement_example.docx"

TITLE, NUMBER, DATES, CUSTOMER = range(4)
# 머리글은 굵은 항목 이름과 값이 다른 run입니다. 값 run만 바꿉니다.
NUMBER_VALUE = 1
RECEIVED_VALUE = 1
COMPLETED_VALUE = 3
CUSTOMER_VALUE = 1
HEADER_ROWS = 1
FIRST_PART_ROW = 1
NEXT_PART_ROW = 2


def set_run(document: DocumentObject, paragraph: int, run: int, text: str) -> None:
    document.paragraphs[paragraph].runs[run].text = text


def fit_rows(table: Table, part_counts: list[int]) -> None:
    """견본 두 행을 복제해 장비별 부품 수만큼 행을 만듭니다."""
    first = table.rows[FIRST_PART_ROW]._tr
    following = table.rows[NEXT_PART_ROW]._tr
    for count in part_counts:
        head = deepcopy(first)
        if count == 1:
            _drop_merge(head)
        first.getparent().append(head)
        for _ in range(count - 1):
            first.getparent().append(deepcopy(following))
    first.getparent().remove(first)
    following.getparent().remove(following)


def set_cell_lines(tc, lines: tuple[str, ...]) -> None:
    """칸의 문단 순서대로 글자만 바꿉니다. 견본 서식은 그대로 둡니다."""
    for paragraph, text in zip(tc.p_lst, lines, strict=True):
        node = paragraph.r_lst[0]
        for child in list(node):
            if child.tag != qn("w:rPr"):
                node.remove(child)
        element = OxmlElement("w:t")
        element.text = text
        element.set(qn("xml:space"), "preserve")
        node.append(element)


def _drop_merge(tr) -> None:
    for merge in tr.findall(f".//{qn('w:vMerge')}"):
        merge.getparent().remove(merge)
