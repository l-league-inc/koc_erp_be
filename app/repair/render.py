from estimate.formio import load_document, save_document
from repair.content import StatementContent, korean_date, mark_lines, work_lines
from repair.formio import (
    COMPLETED_VALUE,
    CUSTOMER,
    CUSTOMER_VALUE,
    DATES,
    FORM_PATH,
    HEADER_ROWS,
    NUMBER,
    NUMBER_VALUE,
    RECEIVED_VALUE,
    TITLE,
    fit_rows,
    set_cell_lines,
    set_run,
)


def render_document(content: StatementContent) -> bytes:
    document = load_document(FORM_PATH)
    set_run(document, TITLE, 0, content.title)
    set_run(document, NUMBER, NUMBER_VALUE, f" {content.document_no}")
    set_run(document, DATES, RECEIVED_VALUE, f" {korean_date(content.received_on)} /  ")
    set_run(document, DATES, COMPLETED_VALUE, f" {korean_date(content.completed_on)}")
    set_run(document, CUSTOMER, CUSTOMER_VALUE, content.customer_line)

    table = document.tables[0]
    fit_rows(table, [len(device.parts) for device in content.devices])
    rows = iter(table._tbl.tr_lst[HEADER_ROWS:])
    for device in content.devices:
        for index, part in enumerate(device.parts):
            cells = next(rows).tc_lst
            if index == 0:
                set_cell_lines(cells[0], (device.serial,))
            set_cell_lines(cells[1], (part.name,))
            set_cell_lines(cells[2], work_lines(part.work))
            set_cell_lines(cells[3], mark_lines(part.action))
            set_cell_lines(cells[4], (part.note,))
    return save_document(document)
