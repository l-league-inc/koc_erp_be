"""출장 취소와 취소 요청입니다.

- 대기 중인 출장: 신청자가 바로 취소합니다. 승인상태가 취소가 됩니다.
- 관리자·소유자: 승인된 출장도 바로 취소합니다. 신청자에게 알림이 갑니다.
- 승인된 출장을 신청자(멤버)가 취소하면 취소 요청이 됩니다. 취소요청이 대기가 되고 관리자에게 알림이 가며,
  결재 대기 목록에 출장 취소(kind trip_cancel)로 나옵니다. 관리자가 승인하면 승인상태가 취소가 되고,
  반려하면 승인 그대로 두고 취소반려사유를 남깁니다. 결과는 신청자에게 알림으로 가고 출장 상세에서도 봅니다.
- 반려됐거나 이미 취소됐거나 복귀 처리된 출장은 취소할 수 없습니다(409).

화면과 MCP 모두 같은 규칙입니다. 권한은 여기서 확인하고 저장은 update_record(trip_cancel=True)로 합니다.
"""

from dataclasses import dataclass
from typing import Any

from django.db import transaction
from ninja.errors import HttpError

from approval.guard import (
    CANCEL_REASON_SLUG,
    CANCEL_REJECT_REASON_SLUG,
    CANCEL_STATUS_SLUG,
    CANCELLED,
    RETURNED_AT_SLUG,
    TRIP_SLUG,
    _metadata,
    _notify_managers,
    ensure_approval_properties,
    requester_slug,
)
from approval.reasons import MAX_REASON_LENGTH, clean_reason, decision_values
from approval.service import _self_id_or_none, is_manager
from leave.balance import APPROVED, REJECTED, WAITING
from workspace.models import Database, Record, RecordActivity
from workspace.page_access import unrestricted
from workspace.utils import export_values, update_record

CANCEL_LABEL = "출장 취소 요청"
TRIP_LABEL = "출장 신청"
_MESSAGE_LIMIT = 200


@dataclass(frozen=True)
class Trip:
    record: Record
    values: dict[str, Any]
    applicant_ids: list[int]
    status: str
    cancel_status: str
    returned: bool

    def text(self, slug: str) -> str:
        return str(self.values.get(slug) or "").strip()


@dataclass(frozen=True)
class Caller:
    manager: bool
    applicant: bool


def _trip_database(workspace_id: int) -> Database:
    database = Database.objects.filter(workspace_id=workspace_id, slug=TRIP_SLUG).first()
    if database is None:
        raise HttpError(404, "출장 데이터베이스가 없습니다.")
    ensure_approval_properties(database)
    return database


def _load(database: Database, record_id: int, *, lock: bool = False) -> Trip:
    rows = Record.objects.filter(id=record_id, database=database)
    if lock:
        rows = rows.select_for_update()
    record = rows.first()
    if record is None:
        raise HttpError(404, "출장 신청을 찾을 수 없습니다.")
    values = export_values(record)
    cards = values.get(requester_slug(TRIP_SLUG)) or []
    applicants = [int(card["id"]) for card in cards if isinstance(card, dict) and card.get("id") is not None]
    return Trip(
        record=record,
        values=values,
        applicant_ids=applicants,
        status=str(values.get("approval_status") or "").strip(),
        cancel_status=str(values.get(CANCEL_STATUS_SLUG) or "").strip(),
        returned=bool(values.get(RETURNED_AT_SLUG)),
    )


def _caller(user, workspace_id: int, trip: Trip) -> Caller:
    manager = is_manager(user, workspace_id)
    self_id = _self_id_or_none(user, workspace_id)
    applicant = self_id is not None and self_id in trip.applicant_ids
    if not manager and not applicant:
        raise HttpError(403, "본인 출장 신청만 취소할 수 있습니다.")
    return Caller(manager=manager, applicant=applicant)


def _blocked(trip: Trip, caller: Caller) -> str:
    """지금 취소할 수 없는 이유입니다. 취소할 수 있으면 빈 문자열입니다."""
    if trip.status == CANCELLED:
        return "이미 취소된 출장입니다."
    if trip.status == REJECTED:
        return "반려된 출장은 취소할 수 없습니다."
    if trip.returned:
        return "복귀 처리된 출장은 취소할 수 없습니다."
    if trip.cancel_status == WAITING and not caller.manager:
        return "이미 취소 요청을 보냈습니다. 관리자 처리를 기다려 주세요."
    return ""


def _mode(trip: Trip, caller: Caller) -> str:
    """cancel은 누르면 바로 취소, request는 관리자 승인을 받는 취소 요청입니다."""
    if _blocked(trip, caller):
        return ""
    return "cancel" if caller.manager or trip.status != APPROVED else "request"


def _state(trip: Trip, caller: Caller, result: str = "") -> dict[str, Any]:
    return {
        "record_id": trip.record.id,
        "title": trip.record.title,
        "result": result,
        "approval_status": trip.status,
        "cancel_status": trip.cancel_status,
        "cancel_reason": trip.text(CANCEL_REASON_SLUG),
        "cancel_reject_reason": trip.text(CANCEL_REJECT_REASON_SLUG),
        "cancel_mode": _mode(trip, caller),
        "blocked_reason": _blocked(trip, caller),
    }


def _clean_cancel_reason(raw: str) -> str:
    text = str(raw or "").strip()
    if len(text) > MAX_REASON_LENGTH:
        raise HttpError(400, f"취소 사유는 {MAX_REASON_LENGTH}자 이하입니다.")
    return text


@unrestricted()
def cancel_state(user, workspace_id: int, record_id: int) -> dict[str, Any]:
    """출장 상세에 보여 줄 취소 상태와, 지금 누를 수 있는 버튼(cancel_mode)입니다."""
    trip = _load(_trip_database(workspace_id), record_id)
    return _state(trip, _caller(user, workspace_id, trip))


@unrestricted()
def cancel_trip(
    user,
    workspace_id: int,
    record_id: int,
    reason: str = "",
    source: str = RecordActivity.Source.USER,
) -> dict[str, Any]:
    """출장을 취소하거나, 승인된 본인 출장이면 취소 요청을 보냅니다. result는 cancelled 또는 requested입니다."""
    database = _trip_database(workspace_id)
    text = _clean_cancel_reason(reason)
    with transaction.atomic():
        trip = _load(database, record_id, lock=True)
        caller = _caller(user, workspace_id, trip)
        blocked = _blocked(trip, caller)
        if blocked:
            raise HttpError(409, blocked)
        values: dict[str, Any]
        if _mode(trip, caller) == "cancel":
            result = "cancelled"
            values = {"approval_status": CANCELLED}
            if trip.cancel_status == WAITING:
                # 관리자가 요청을 보고 바로 취소했으면 요청도 승인으로 닫습니다.
                values[CANCEL_STATUS_SLUG] = APPROVED
        else:
            result = "requested"
            values = {CANCEL_STATUS_SLUG: WAITING}
            if trip.text(CANCEL_REJECT_REASON_SLUG):
                values[CANCEL_REJECT_REASON_SLUG] = None
        stored = trip.text(CANCEL_REASON_SLUG)
        if result == "requested":
            if text != stored:
                values[CANCEL_REASON_SLUG] = text or None
        elif text and not (trip.cancel_status == WAITING and stored):
            # 신청자가 요청에 적은 사유는 관리자가 바로 취소해도 남깁니다.
            values[CANCEL_REASON_SLUG] = text
        update_record(user, trip.record.id, {"values": values}, source, trip_cancel=True)
        saved = _load(database, record_id)
    if result == "requested":
        _notify_managers(user, workspace_id, saved.record, CANCEL_LABEL)
    else:
        _notify_applicant(user, workspace_id, saved, TRIP_LABEL, CANCELLED, text)
    return _state(saved, caller, result)


def decide_trip_cancel(
    user,
    workspace_id: int,
    record_id: int,
    decision: str,
    source: str,
    reason: str = "",
) -> None:
    """관리자가 취소 요청을 승인하거나 반려합니다. 관리자 확인은 approval.service.decide가 먼저 합니다."""
    database = _trip_database(workspace_id)
    with transaction.atomic():
        trip = _load(database, record_id, lock=True)
        if trip.cancel_status != WAITING:
            raise HttpError(409, "대기 중인 출장 취소 요청만 승인하거나 반려할 수 있습니다.")
        values: dict[str, Any] = {CANCEL_STATUS_SLUG: decision}
        values.update(decision_values(trip.record, decision, reason, slug=CANCEL_REJECT_REASON_SLUG))
        if decision == APPROVED:
            values["approval_status"] = CANCELLED
        update_record(user, trip.record.id, {"values": values}, source, trip_cancel=True)
        saved = _load(database, record_id)
    _notify_applicant(
        user, workspace_id, saved, CANCEL_LABEL, decision, clean_reason(reason) if decision == REJECTED else ""
    )


def _notify_applicant(user, workspace_id: int, trip: Trip, label: str, status: str, reason: str) -> None:
    """신청자에게 결과를 알립니다. 본인이 처리했거나 연결된 계정이 없으면 보내지 않습니다."""
    if len(trip.applicant_ids) != 1:
        return
    try:
        from employee.employment import linked_user
        from notification.utils import make_notification_sync
    except Exception:
        return
    employee = Record.objects.filter(id=trip.applicant_ids[0]).first()
    target = linked_user(employee) if employee is not None else None
    if target is None or target.id == user.id:
        return
    message = f"{label}이 {status}되었습니다. ({trip.record.title})"
    if reason:
        message = f"{message} 사유: {reason}"
    if len(message) > _MESSAGE_LIMIT:
        # 알림 문구 칸은 200자입니다. 사유 전체는 metadata에 남깁니다.
        message = message[: _MESSAGE_LIMIT - 1] + "…"
    metadata = {
        **_metadata("approval_decision", workspace_id, trip.record),
        "decision": status,
        "approval_kind": "trip_cancel",
    }
    if reason:
        metadata["reason"] = reason
    try:
        make_notification_sync(target, message, metadata)
    except Exception:
        return
