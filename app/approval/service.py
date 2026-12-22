"""결재 신청, 대기 목록, 승인·반려입니다.

휴가·야근·지출 신청·구매 요청·출장 신청과 승인된 출장의 취소 요청을 한곳에서 보고 결정합니다.

- 신청: 지출·구매·출장은 본인 임직원 기록으로만 올라가고 상태는 대기입니다(approval.guard).

- 대기 목록: 관리자·소유자는 워크스페이스 전체, 멤버는 본인 신청만 봅니다.
- 결정: 관리자·소유자만 할 수 있고 대기 중인 건만 바꿉니다.
  MCP에서 불러도 관리자 확인을 마친 뒤 `manager_decision=True`로 저장하므로
  일반 레코드 수정과 달리 승인 규칙이 적용됩니다. 활동 기록의 출처는 호출 경로 그대로 남습니다.
"""

from dataclasses import dataclass
from datetime import date
from typing import Any

from django.db import transaction
from django.utils import timezone
from ninja.errors import HttpError

from approval.guard import (
    CANCEL_REJECT_REASON_SLUG,
    CANCEL_STATUS_SLUG,
    CANCELLED,
    EXPENSE_SLUG,
    PURCHASE_SLUG,
    TRIP_SLUG,
    ensure_approval_properties,
    requester_slug,
)
from approval.reasons import OVERTIME_REJECT_REASON_SLUG, REJECT_REASON_SLUG, decision_values
from attendance.guard import _self_employee_id
from leave.balance import LEAVE_SLUG, REJECTED, WAITING
from leave.guard import _safe_ids
from workspace.models import Database, PropertyValue, Record, RecordActivity, WorkspaceMember
from workspace.page_access import unrestricted
from workspace.utils import create_record, export_values, get_membership, update_record

PENDING_LIMIT = 100
MANAGER_ROLES = {WorkspaceMember.Role.OWNER, WorkspaceMember.Role.ADMIN}


@dataclass(frozen=True)
class Kind:
    key: str
    label: str
    slug: str
    status_slug: str
    summary_slugs: tuple[str, ...]
    requester: str = "employee"
    reason_slug: str = REJECT_REASON_SLUG


KINDS: dict[str, Kind] = {
    "leave": Kind(
        "leave",
        "휴가",
        LEAVE_SLUG,
        "approval_status",
        ("leave_type", "start_date", "end_date", "days", "reason"),
    ),
    "overtime": Kind(
        "overtime",
        "야근",
        "attendance",
        "overtime_status",
        ("work_date", "check_in", "check_out", "overtime_minutes", "overtime_reason"),
        reason_slug=OVERTIME_REJECT_REASON_SLUG,
    ),
    "expense": Kind(
        "expense",
        "지출 신청",
        EXPENSE_SLUG,
        "approval_status",
        ("amount", "spent_on", "reason"),
    ),
    "purchase": Kind(
        "purchase",
        "구매 요청",
        PURCHASE_SLUG,
        "approval_status",
        ("item", "quantity", "amount", "vendor", "needed_on", "reason"),
    ),
    "trip": Kind(
        "trip",
        "출장 신청",
        TRIP_SLUG,
        "approval_status",
        ("destination", "period", "purpose", "estimated_cost"),
        requester=requester_slug(TRIP_SLUG),
    ),
    # 승인된 출장을 신청자가 취소하려는 요청입니다(approval.trip_cancel).
    "trip_cancel": Kind(
        "trip_cancel",
        "출장 취소",
        TRIP_SLUG,
        CANCEL_STATUS_SLUG,
        ("destination", "period", "purpose", "cancel_reason"),
        requester=requester_slug(TRIP_SLUG),
        reason_slug=CANCEL_REJECT_REASON_SLUG,
    ),
}
# 결정 시각이 아니라 요청이 들어간 시각을 신청 시각으로 보여 줄 종류입니다.
_REQUESTED_AT_UPDATED = frozenset({"overtime", "trip_cancel"})


def is_manager(user, workspace_id: int) -> bool:
    return get_membership(user, workspace_id).role in MANAGER_ROLES


@unrestricted()
def pending(user, workspace_id: int) -> dict[str, Any]:
    manager = is_manager(user, workspace_id)
    self_id = None if manager else _self_id_or_none(user, workspace_id)
    items: list[dict[str, Any]] = []
    if manager or self_id is not None:
        for kind in KINDS.values():
            items.extend(_pending_of(kind, workspace_id, None if manager else self_id))
    items.sort(key=lambda item: item["requested_at"], reverse=True)
    items = items[:PENDING_LIMIT]
    return {"is_manager": manager, "count": len(items), "items": items}


@unrestricted()
def decide(
    user,
    workspace_id: int,
    kind_key: str,
    record_id: int,
    decision: str,
    source: str = RecordActivity.Source.USER,
    reason: str = "",
) -> dict[str, Any]:
    kind = _kind(kind_key)
    if not is_manager(user, workspace_id):
        raise HttpError(403, f"{kind.label} 승인·반려는 관리자만 할 수 있습니다.")
    if decision not in {"승인", "반려"}:
        raise HttpError(400, "승인 또는 반려만 선택할 수 있습니다.")
    database = _database(workspace_id, kind.slug)
    if database is None:
        raise HttpError(404, f"{kind.label} 데이터베이스가 없습니다.")

    if kind.key == "leave":
        from leave.service import decide_leave

        decide_leave(user, workspace_id, record_id, decision, source, reason)
    elif kind.key == "trip_cancel":
        from approval.trip_cancel import decide_trip_cancel

        decide_trip_cancel(user, workspace_id, record_id, decision, source, reason)
    elif kind.key == "overtime":
        from attendance.service import decide_overtime

        with transaction.atomic():
            _lock_waiting(database, kind, record_id)
            decide_overtime(user, workspace_id, record_id, decision, source, reason)
    else:
        ensure_approval_properties(database)
        with transaction.atomic():
            record = _lock_waiting(database, kind, record_id)
            values: dict[str, Any] = {kind.status_slug: decision}
            values.update(decision_values(record, decision, reason))
            update_record(
                user,
                record.id,
                {"values": values},
                source,
                manager_decision=True,
            )
    record = Record.objects.get(id=record_id)
    exported = export_values(record)
    status = str(exported.get(kind.status_slug) or "")
    reject_reason = str(exported.get(kind.reason_slug) or "").strip()
    return {
        "kind": kind.key,
        "record_id": record.id,
        "title": record.title,
        "status": status,
        "reject_reason": reject_reason,
    }


def _kind(key: str) -> Kind:
    kind = KINDS.get(key)
    if kind is None:
        raise HttpError(400, "kind는 leave, overtime, expense, purchase, trip, trip_cancel 중 하나입니다.")
    return kind


def _database(workspace_id: int, slug: str) -> Database | None:
    return Database.objects.filter(workspace_id=workspace_id, slug=slug).first()


def _lock_waiting(database: Database, kind: Kind, record_id: int) -> Record:
    record = Record.objects.select_for_update().filter(id=record_id, database=database).first()
    if record is None:
        raise HttpError(404, f"{kind.label} 기록을 찾을 수 없습니다.")
    current = str(export_values(record).get(kind.status_slug) or "").strip()
    if current != WAITING:
        raise HttpError(409, f"대기 중인 {kind.label}만 승인하거나 반려할 수 있습니다.")
    return record


def _self_id_or_none(user, workspace_id: int) -> int | None:
    try:
        return _self_employee_id(user, workspace_id)
    except HttpError:
        return None


def _pending_of(kind: Kind, workspace_id: int, only_employee: int | None) -> list[dict[str, Any]]:
    database = _database(workspace_id, kind.slug)
    if database is None:
        return []
    record_ids = list(
        PropertyValue.objects.filter(
            property__database=database,
            property__slug=kind.status_slug,
            text_value=WAITING,
            record__deleted_at__isnull=True,
        ).values_list("record_id", flat=True)
    )
    if only_employee is not None:
        owners = PropertyValue.objects.filter(
            record_id__in=record_ids,
            property__slug=kind.requester,
        ).values_list("record_id", "json_value")
        record_ids = [rid for rid, raw in owners if only_employee in _safe_ids(raw)]
    records = Record.objects.filter(id__in=record_ids, database=database).order_by("-updated_at")[
        :PENDING_LIMIT
    ]
    return [_item(kind, database, record) for record in records]


def _item(kind: Kind, database: Database, record: Record) -> dict[str, Any]:
    values = export_values(record)
    cards = values.get(kind.requester) or []
    employee = None
    if cards and isinstance(cards[0], dict) and cards[0].get("id") is not None:
        employee = {"id": int(cards[0]["id"]), "title": str(cards[0].get("title") or "")}
    summary = {slug: values.get(slug) for slug in kind.summary_slugs if slug in values}
    requested_at = record.updated_at if kind.key in _REQUESTED_AT_UPDATED else record.created_at
    return {
        "kind": kind.key,
        "kind_label": kind.label,
        "record_id": record.id,
        "database_id": database.id,
        "title": record.title,
        "employee": employee,
        "requested_at": requested_at,
        "values": summary,
    }


# ── 신청 ─────────────────────────────────────────────────────────────


@unrestricted()
def request_trip(
    user,
    workspace_id: int,
    *,
    destination: str,
    purpose: str,
    start_date: date,
    end_date: date | None,
    estimated_cost: int | None,
    source: str = RecordActivity.Source.USER,
) -> dict[str, Any]:
    """본인 출장을 신청합니다. 같은 날 시작하는 본인 출장이 대기·승인 상태로 있으면 409입니다(반려·취소는 빼고 봅니다)."""
    kind = KINDS["trip"]
    database = _request_database(user, workspace_id, kind)
    employee = _self_employee(user, workspace_id)
    end = end_date or start_date
    if end < start_date:
        raise HttpError(400, "종료일은 시작일보다 빠를 수 없습니다.")
    destination = str(destination or "").strip()
    purpose = str(purpose or "").strip()
    if not destination and not purpose:
        raise HttpError(400, "출장지나 출장 목적 중 하나는 필요합니다.")
    if _has_trip_on(database, employee.id, start_date):
        raise HttpError(409, f"{start_date.isoformat()}에 시작하는 출장 신청이 이미 있습니다.")
    values: dict[str, Any] = {
        "applicant": [employee.id],
        "period": {"start": start_date.isoformat(), "end": end.isoformat()},
        "submitted_at": _now_text(),
        "approval_status": WAITING,
    }
    if destination:
        values["destination"] = destination
    if purpose:
        values["purpose"] = purpose
    if estimated_cost is not None:
        values["estimated_cost"] = _non_negative(estimated_cost, "예상 경비는")
    title = f"{start_date:%Y.%m.%d} {employee.title} {destination or '출장'}".strip()
    return _create_request(user, database, kind, title, values, source)


@unrestricted()
def request_expense(
    user,
    workspace_id: int,
    *,
    title: str,
    amount: int,
    spent_on: date,
    category: str,
    reason: str,
    source: str = RecordActivity.Source.USER,
) -> dict[str, Any]:
    """본인 지출 신청을 올립니다. 상태는 대기입니다."""
    kind = KINDS["expense"]
    database = _request_database(user, workspace_id, kind)
    employee = _self_employee(user, workspace_id)
    values: dict[str, Any] = {
        "employee": [employee.id],
        "amount": _non_negative(amount, "금액은"),
        "spent_on": spent_on.isoformat(),
        "approval_status": WAITING,
    }
    if str(category or "").strip():
        values["category"] = str(category).strip()
    if str(reason or "").strip():
        values["reason"] = str(reason).strip()
    name = str(title or "").strip() or f"{spent_on:%Y.%m.%d} {employee.title} {category or '지출'}"
    return _create_request(user, database, kind, name, values, source)


@unrestricted()
def request_purchase(
    user,
    workspace_id: int,
    *,
    title: str,
    quantity: int | None,
    amount: int | None,
    needed_on: date | None,
    reason: str,
    item_id: int | None,
    vendor_id: int | None,
    source: str = RecordActivity.Source.USER,
) -> dict[str, Any]:
    """본인 구매 요청을 올립니다. 품목·거래처는 같은 워크스페이스 재고·거래처 레코드 id입니다."""
    kind = KINDS["purchase"]
    database = _request_database(user, workspace_id, kind)
    employee = _self_employee(user, workspace_id)
    name = str(title or "").strip()
    if not name:
        raise HttpError(400, "요청명이 필요합니다.")
    values: dict[str, Any] = {"employee": [employee.id], "approval_status": WAITING}
    if quantity is not None:
        values["quantity"] = _non_negative(quantity, "수량은")
    if amount is not None:
        values["amount"] = _non_negative(amount, "예상금액은")
    if needed_on is not None:
        values["needed_on"] = needed_on.isoformat()
    if str(reason or "").strip():
        values["reason"] = str(reason).strip()
    if item_id is not None:
        values["item"] = [_related_id(workspace_id, "inventory", item_id, "품목")]
    if vendor_id is not None:
        values["vendor"] = [_related_id(workspace_id, "clients", vendor_id, "거래처")]
    return _create_request(user, database, kind, name, values, source)


def _request_database(user, workspace_id: int, kind: Kind) -> Database:
    get_membership(user, workspace_id)
    database = _database(workspace_id, kind.slug)
    if database is None:
        raise HttpError(400, f"{kind.label} 데이터베이스가 없습니다.")
    return database


def _self_employee(user, workspace_id: int) -> Record:
    return Record.objects.get(id=_self_employee_id(user, workspace_id))


def _create_request(
    user,
    database: Database,
    kind: Kind,
    title: str,
    values: dict[str, Any],
    source: str,
) -> dict[str, Any]:
    slugs = set(database.properties.values_list("slug", flat=True)) | {"approval_status", "approver"}
    unknown = sorted(slug for slug in values if slug not in slugs)
    if unknown:
        raise HttpError(400, f"{kind.label} 데이터베이스에 없는 속성입니다: {', '.join(unknown)}")
    with transaction.atomic():
        saved = create_record(user, database.id, {"title": title[:300], "values": values}, source)
    return _item(kind, database, Record.objects.get(id=saved["id"]))


def _has_trip_on(database: Database, employee_id: int, start: date) -> bool:
    mine = [
        record_id
        for record_id, raw in PropertyValue.objects.filter(
            property__database=database,
            property__slug="applicant",
            record__deleted_at__isnull=True,
        ).values_list("record_id", "json_value")
        if employee_id in _safe_ids(raw)
    ]
    for record in Record.objects.filter(id__in=mine):
        values = export_values(record)
        if str(values.get("approval_status") or "") in {REJECTED, CANCELLED}:
            continue
        period = values.get("period")
        begin = period.get("start") if isinstance(period, dict) else period
        if str(begin or "").startswith(start.isoformat()):
            return True
    return False


def _related_id(workspace_id: int, slug: str, record_id: int, label: str) -> int:
    exists = Record.objects.filter(
        id=record_id,
        database__workspace_id=workspace_id,
        database__slug=slug,
    ).exists()
    if not exists:
        raise HttpError(400, f"{label} 레코드를 찾을 수 없습니다.")
    return int(record_id)


def _non_negative(value: int, subject: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise HttpError(400, f"{subject} 0 이상의 정수입니다.")
    return value


def _now_text() -> str:
    current = timezone.now()
    if timezone.is_aware(current):
        current = timezone.make_naive(current)
    return current.replace(microsecond=0).isoformat()
