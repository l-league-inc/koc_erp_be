"""수리내역서 미리보기, 발급, 취소입니다.

미리보기는 아무것도 저장하지 않습니다. 재고는 발급할 때만 빠지고 취소할 때만 돌아옵니다.
"""

import base64
import re
from dataclasses import asdict
from typing import Any

from django.db import transaction
from django.utils import timezone
from ninja.errors import HttpError

from estimate.errors import EstimateError
from estimate.pdf import PDF_MIME
from estimate.pdf import render_pdf as convert_pdf
from estimate.service import DOCX_MIME
from repair.compose import draft_from_instruction
from repair.content import build_content
from repair.errors import RepairError
from repair.models import RepairStatement, RepairStockMovement
from repair.render import render_document
from repair.schema import RepairDraft, RepairIssueSchema, RepairSendSchema
from repair.stock import (
    QUANTITY_SLUG,
    StockShortage,
    current_quantities,
    resolve_items,
    stock_lines,
)
from repair.validate import verify_document
from workspace.models import PropertyValue, Record, Workspace, WorkspaceMember
from workspace.page_access import unrestricted
from workspace.utils import export_values, get_membership, update_record

AFTER_SERVICE_SLUG = "after_service"
_MANAGER_ROLES = {WorkspaceMember.Role.OWNER, WorkspaceMember.Role.ADMIN}
_MAX_PAGE_SIZE = 100


def build_document(draft: RepairDraft, document_no: str | None = None) -> bytes:
    content = build_content(draft, document_no) if document_no else build_content(draft)
    document = render_document(content)
    verify_document(document, content)
    return document


def preview(user, workspace_id: int, draft: RepairDraft) -> dict[str, Any]:
    get_membership(user, workspace_id)
    document = build_document(draft)
    resolved, unmatched = resolve_items(workspace_id, draft)
    return {
        "filename": _filename(resolved, "미리보기", "docx"),
        "content_type": DOCX_MIME,
        "draft": resolved.model_dump(mode="json"),
        "stock": [line.as_dict() for line in stock_lines(resolved)],
        "unmatched": [asdict(part) for part in unmatched],
        "docx_base64": base64.b64encode(document).decode("ascii"),
    }


def preview_from_instruction(user, workspace_id: int, instruction: str, model: str = "") -> dict[str, Any]:
    get_membership(user, workspace_id)
    return preview(user, workspace_id, draft_from_instruction(user, instruction, model))


@unrestricted()
def issue(
    user,
    payload: RepairIssueSchema,
    source: str,
    *,
    accepted: dict[int, float] | None = None,
) -> RepairStatement:
    """문서번호를 붙여 발급하고 교체 부품을 재고에서 뺍니다. 하나라도 실패하면 모두 되돌립니다.

    accepted는 사용자가 이미 확인한 품목별 부족 수량입니다. 그보다 더 부족해졌으면 멈춥니다.
    """
    get_membership(user, payload.workspace_id)
    with transaction.atomic():
        # 발급을 한 건씩 처리해 문서번호와 요청 번호가 겹치지 않게 합니다.
        Workspace.objects.select_for_update(no_key=True).get(id=payload.workspace_id)
        draft, unmatched = resolve_items(payload.workspace_id, payload.draft)
        existing = RepairStatement.objects.filter(
            workspace_id=payload.workspace_id, request_id=payload.request_id
        ).first()
        if existing is not None:
            return _same_request(existing, draft, payload.after_service_id)
        if unmatched:
            names = ", ".join(f"{part.serial} {part.name}" for part in unmatched)
            raise RepairError(f"재고 품목을 정하지 못했습니다. 품목을 골라 주세요: {names}")
        after_service = _after_service(payload.workspace_id, payload.after_service_id)

        lines = stock_lines(draft, lock=True)
        if not payload.allow_shortage:
            known = accepted or {}
            blocked = [line for line in lines if line.shortage > known.get(line.item_id, 0)]
            if blocked:
                raise StockShortage(blocked)

        number = _next_number(payload.workspace_id, draft)
        build_document(draft, number)
        statement = RepairStatement.objects.create(
            workspace_id=payload.workspace_id,
            request_id=payload.request_id,
            document_no=number,
            draft=draft.model_dump(mode="json"),
            issued_by=user,
            after_service=after_service,
        )
        for line in lines:
            RepairStockMovement.objects.create(
                statement=statement,
                item_id=line.item_id,
                item_title=line.item_title,
                required=line.required,
                deducted=line.deducted,
                shortage=line.shortage,
            )
            if line.deducted:
                _save_values(user, line.item_id, {QUANTITY_SLUG: format(line.remaining, "f")}, source)
        if after_service is not None:
            _write_after_service(user, statement, after_service, draft, source)
    return statement


@unrestricted()
def cancel(user, statement_id: int, source: str) -> RepairStatement:
    """발급을 취소하고 실제로 뺀 수량만 재고에 되돌립니다."""
    workspace_id = get_statement(user, statement_id).workspace_id
    with transaction.atomic():
        Workspace.objects.select_for_update(no_key=True).get(id=workspace_id)
        statement = get_statement(user, statement_id)
        role = get_membership(user, workspace_id).role
        if statement.issued_by_id != user.id and role not in _MANAGER_ROLES:
            raise HttpError(403, "발급한 사람이나 관리자만 취소할 수 있습니다.")
        _require_issued(statement)
        _restore_stock(user, statement, source)
        _restore_after_service(user, statement, source)
        statement.status = RepairStatement.Status.CANCELLED
        statement.cancelled_by = user
        statement.cancelled_at = timezone.now()
        statement.save(update_fields=["status", "cancelled_by", "cancelled_at", "updated_at"])
    return statement


def get_statement(user, statement_id: int) -> RepairStatement:
    """응답에 쓰는 관계를 함께 읽습니다."""
    statement = (
        RepairStatement.objects.select_related("issued_by", "cancelled_by")
        .prefetch_related("movements")
        .filter(id=statement_id)
        .first()
    )
    if statement is None:
        raise HttpError(404, "수리내역서를 찾을 수 없습니다.")
    get_membership(user, statement.workspace_id)
    return statement


def list_statements(user, workspace_id: int, page: int = 1, page_size: int = 20) -> dict[str, Any]:
    get_membership(user, workspace_id)
    page = max(page, 1)
    page_size = min(max(page_size, 1), _MAX_PAGE_SIZE)
    rows = (
        RepairStatement.objects.filter(workspace_id=workspace_id)
        .select_related("issued_by", "cancelled_by")
        .prefetch_related("movements")
        .order_by("-id")
    )
    start = (page - 1) * page_size
    return {
        "count": rows.count(),
        "page": page,
        "page_size": page_size,
        "data": list(rows[start : start + page_size]),
    }


def issued_docx(user, statement_id: int) -> tuple[str, bytes]:
    statement = get_statement(user, statement_id)
    _require_issued(statement)
    draft = RepairDraft.model_validate(statement.draft)
    return _filename(draft, statement.document_no, "docx"), build_document(draft, statement.document_no)


def issued_pdf(user, statement_id: int) -> tuple[str, bytes]:
    filename, document = issued_docx(user, statement_id)
    try:
        return filename.removesuffix("docx") + "pdf", convert_pdf(document)
    except EstimateError as exc:
        raise RepairError(str(exc)) from None


def pdf_payload(user, statement_id: int) -> dict[str, Any]:
    filename, pdf = issued_pdf(user, statement_id)
    return {
        "filename": filename,
        "content_type": PDF_MIME,
        "pdf_base64": base64.b64encode(pdf).decode("ascii"),
    }


def send_statement(user, statement_id: int, payload: RepairSendSchema) -> dict[str, Any]:
    from mail.service import send_message

    filename, pdf = issued_pdf(user, statement_id)
    statement = get_statement(user, statement_id)
    draft = RepairDraft.model_validate(statement.draft)
    result = send_message(
        user,
        to=payload.to,
        subject=payload.subject.strip() or f"수리내역서 {statement.document_no}",
        body=payload.body.strip()
        or f"{draft.client} {draft.department} 수리내역서를 첨부합니다.\n문서번호 {statement.document_no}",
        cc=payload.cc,
        bcc=payload.bcc,
        attachments=[(filename, pdf, PDF_MIME)],
        send_as=payload.send_as,
        workspace_id=statement.workspace_id,
    )
    return {**result, "filename": filename}


def repair_result(draft: RepairDraft) -> str:
    """A/S 대장 조치결과에 적는 문장입니다. 예: LP1: 베터리, 전면판넬 교체"""
    devices = []
    for device in draft.devices:
        groups = []
        for action in dict.fromkeys(part.action for part in device.parts):
            names = ", ".join(part.name.strip() for part in device.parts if part.action == action)
            groups.append(f"{names} {action}")
        devices.append(f"{device.serial.strip()}: {', '.join(groups)}")
    return " / ".join(devices)


def _same_request(
    statement: RepairStatement, draft: RepairDraft, after_service_id: int | None
) -> RepairStatement:
    if (
        statement.draft != draft.model_dump(mode="json")
        or statement.after_service_id != after_service_id
    ):
        raise HttpError(409, "같은 요청 번호로 이미 다른 내용을 발급했습니다.")
    return statement


def _require_issued(statement: RepairStatement) -> None:
    if statement.status != RepairStatement.Status.ISSUED:
        raise HttpError(409, "취소한 수리내역서입니다.")


def _next_number(workspace_id: int, draft: RepairDraft) -> str:
    """완료월별 다음 번호입니다. 손으로 쓴 A/S 대장 번호와 취소한 번호도 건너뜁니다."""
    month = f"AS-{draft.completed_on:%Y-%m}-"
    used = [
        *RepairStatement.all_objects.filter(
            workspace_id=workspace_id, document_no__contains=month
        ).values_list("document_no", flat=True),
        *PropertyValue.objects.filter(
            record__database__workspace_id=workspace_id,
            record__database__slug=AFTER_SERVICE_SLUG,
            record__deleted_at__isnull=True,
            property__slug="source_no",
            text_value__contains=month,
        ).values_list("text_value", flat=True),
    ]
    pattern = re.compile(rf"{re.escape(month)}(\d+)")
    taken = [int(found) for text in used for found in pattern.findall(text)]
    return f"{' '.join(draft.product_code.split())} {month}{max(taken, default=0) + 1:03d}"


def _after_service(workspace_id: int, record_id: int | None) -> Record | None:
    if record_id is None:
        return None
    record = (
        Record.objects.select_related("database")
        .filter(
            id=record_id,
            database__workspace_id=workspace_id,
            database__slug=AFTER_SERVICE_SLUG,
        )
        .first()
    )
    if record is None:
        raise RepairError("A/S 접수 건을 찾을 수 없습니다.")
    return record


def _write_after_service(
    user, statement: RepairStatement, record: Record, draft: RepairDraft, source: str
) -> None:
    slugs = set(record.database.properties.values_list("slug", flat=True))
    values = {
        "source_no": statement.document_no,
        "serial_no": ", ".join(device.serial.strip() for device in draft.devices),
        "unit_count": len(draft.devices),
        "completed_on": draft.completed_on.isoformat(),
        "result": repair_result(draft),
    }
    values = {slug: value for slug, value in values.items() if slug in slugs}
    before = export_values(record)
    _save_values(user, record.id, values, source)
    after = export_values(Record.objects.get(id=record.id))
    statement.after_service_before = {slug: before.get(slug) for slug in values}
    statement.after_service_after = {slug: after.get(slug) for slug in values}
    statement.save(update_fields=["after_service_before", "after_service_after", "updated_at"])


def _restore_stock(user, statement: RepairStatement, source: str) -> None:
    moves = [move for move in statement.movements.all() if move.deducted]
    present = set(
        Record.objects.filter(id__in=[move.item_id for move in moves]).values_list("id", flat=True)
    )
    current = current_quantities(sorted(present), lock=True)
    for move in sorted(moves, key=lambda move: move.item_id or 0):
        if move.item_id not in present:
            raise HttpError(409, f"{move.item_title} 품목이 삭제되어 재고를 되돌릴 수 없습니다.")
        if move.item_id not in current:
            raise HttpError(409, f"{move.item_title}의 현재고가 비어 있어 재고를 되돌릴 수 없습니다.")
        total = current[move.item_id] + move.deducted
        _save_values(user, move.item_id, {QUANTITY_SLUG: format(total, "f")}, source)


def _restore_after_service(user, statement: RepairStatement, source: str) -> None:
    """발급할 때 적은 값이 그대로인 칸만 되돌립니다. 그 뒤에 고친 값은 건드리지 않습니다."""
    record = Record.objects.filter(id=statement.after_service_id).first()
    if record is None:
        return
    now = export_values(record)
    values = {
        slug: statement.after_service_before.get(slug)
        for slug, written in statement.after_service_after.items()
        if slug in now and now[slug] == written
    }
    if values:
        _save_values(user, record.id, values, source)


def _save_values(user, record_id: int, values: dict[str, Any], source: str) -> None:
    update_record(user, record_id, {"values": values}, source)


def _filename(draft: RepairDraft, label: str, suffix: str) -> str:
    name = f"수리내역서_{draft.client}_{draft.department}_{label}"
    safe = "".join(char for char in name if char not in '\\/:*?"<>|\r\n')
    return f"{' '.join(safe.split())}.{suffix}"

