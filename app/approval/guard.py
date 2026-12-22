"""지출 신청서·구매 요청·출장 신청 레코드 저장 규칙입니다.

표 편집, 에이전트, MCP 모두 같은 레코드 저장 경로를 타므로 여기서 한 번에 막습니다.

- 멤버(또는 사람이 아닌 경로): 본인 신청만 쓸 수 있습니다. 승인상태는 늘 대기가 되고,
  승인자는 바꿀 수 없으며, 승인된 신청은 고치거나 지울 수 없습니다.
- 관리자·소유자(사용자 화면): 승인·반려를 포함해 무엇이든 고칠 수 있습니다.
- 출장 복귀시각은 출장 복귀 처리(attendance.service.return_from_trip)만 지금 시각으로 넣습니다.
  멤버와 MCP·에이전트 저장은 이 칸을 바꿀 수 없고, 관리자는 사용자 화면에서 고칠 수 있습니다.
- 출장 취소(승인상태 취소)와 취소 요청 칸(취소요청·취소사유·취소반려사유)은 출장 취소 처리
  (approval.trip_cancel)만 씁니다. 멤버 저장은 이 칸을 바꿀 수 없고 취소된 출장은 고칠 수 없습니다.
"""

from dataclasses import dataclass, field
from typing import Any

from ninja.errors import HttpError

from approval.reasons import (
    REJECT_REASON_SLUG,
    clean_reason,
    ensure_reason_property,
    incoming_reason,
    reject_member_reason_write,
    stored_reason,
    with_reason,
)
from attendance.guard import _clock_changed, _employee_ids, _is_manager, _self_employee_id
from leave.balance import APPROVED, REJECTED, WAITING, ensure_property
from leave.guard import STATUS_OPTIONS, _add_options, _option, _safe_ids, _self_id
from workspace.models import Database, Property, PropertyValue, Record, RecordActivity, WorkspaceMember

EXPENSE_SLUG = "expense_request"
PURCHASE_SLUG = "purchase_request"
TRIP_SLUG = "trip"
RETURNED_AT_SLUG = "returned_at"
RETURNED_AT_NAME = "복귀시각"
# 출장만 쓰는 승인상태입니다. 취소된 출장은 근태의 오늘 출장과 같은 날 중복 신청 확인에서 빠집니다.
CANCELLED = "취소"
CANCEL_STATUS_SLUG = "cancel_status"
CANCEL_STATUS_NAME = "취소요청"
CANCEL_REASON_SLUG = "cancel_reason"
CANCEL_REASON_NAME = "취소사유"
CANCEL_REJECT_REASON_SLUG = "cancel_reject_reason"
CANCEL_REJECT_REASON_NAME = "취소반려사유"
CANCEL_SLUGS = (CANCEL_STATUS_SLUG, CANCEL_REASON_SLUG, CANCEL_REJECT_REASON_SLUG)
TRIP_STATUS_OPTIONS = (*STATUS_OPTIONS, {"id": "cancelled", "name": CANCELLED, "color": "default"})
APPROVAL_LABELS: dict[str, str] = {
    EXPENSE_SLUG: "지출 신청",
    PURCHASE_SLUG: "구매 요청",
    TRIP_SLUG: "출장 신청",
}
APPROVAL_SLUGS = frozenset(APPROVAL_LABELS)
# 신청자를 담는 관계 속성입니다. 출장은 예전부터 applicant를 씁니다.
REQUESTER_SLUGS: dict[str, str] = {
    EXPENSE_SLUG: "employee",
    PURCHASE_SLUG: "employee",
    TRIP_SLUG: "applicant",
}


def requester_slug(database_slug: str) -> str:
    return REQUESTER_SLUGS.get(database_slug, "employee")


@dataclass
class ApprovalState:
    employee_ids: list[int] = field(default_factory=list)
    status: str = ""
    approver_ids: list[int] = field(default_factory=list)

    def is_empty(self) -> bool:
        return not self.employee_ids and not self.status and not self.approver_ids


def ensure_approval_properties(database: Database) -> None:
    """승인상태 선택지(대기/승인/반려), 반려사유, 승인자 열이 없으면 붙입니다. 출장에는 복귀시각도 붙입니다."""
    if database.slug not in APPROVAL_SLUGS:
        return
    trip = database.slug == TRIP_SLUG
    options = TRIP_STATUS_OPTIONS if trip else STATUS_OPTIONS
    if trip:
        ensure_property(database, RETURNED_AT_SLUG, RETURNED_AT_NAME, Property.Type.DATE, {})
    status = ensure_property(
        database,
        "approval_status",
        "승인상태",
        Property.Type.STATUS,
        {"options": [dict(option) for option in options]},
    )
    _add_options(status, options)
    ensure_reason_property(database)
    if trip:
        _ensure_cancel_properties(database)
    if not database.properties.filter(slug="approver").exists():
        employees = Database.objects.filter(workspace_id=database.workspace_id, slug="employees").first()
        if employees is not None:
            ensure_property(
                database,
                "approver",
                "승인자",
                Property.Type.RELATION,
                {"database_id": employees.id},
            )


def _ensure_cancel_properties(database: Database) -> None:
    cancel = ensure_property(
        database,
        CANCEL_STATUS_SLUG,
        CANCEL_STATUS_NAME,
        Property.Type.STATUS,
        {"options": [dict(option) for option in STATUS_OPTIONS]},
    )
    _add_options(cancel, STATUS_OPTIONS)
    ensure_reason_property(database, CANCEL_REASON_SLUG, CANCEL_REASON_NAME)
    ensure_reason_property(database, CANCEL_REJECT_REASON_SLUG, CANCEL_REJECT_REASON_NAME)


def guard_approval_write(
    user,
    database: Database,
    values: dict[str, Any] | None,
    record: Record | None = None,
    *,
    source: str = "",
    decision: bool = False,
    clock: bool = False,
    trip_cancel: bool = False,
) -> None:
    """신청 레코드에 들어갈 신청자·승인상태·승인자를 확인하고 맞춥니다.

    decision=True는 관리자 확인을 마친 전용 결정 서비스(승인·반려)만 넘깁니다.
    clock=True는 본인 확인을 마친 출장 복귀 처리만 넘깁니다. 승인된 출장에도 복귀시각을 넣습니다.
    trip_cancel=True는 신청자·관리자 확인을 마친 출장 취소 처리(approval.trip_cancel)만 넘깁니다.
    """
    if database.slug not in APPROVAL_SLUGS or values is None or clock or trip_cancel:
        return
    ensure_approval_properties(database)
    stored = _stored_state(record)
    incoming = _incoming_state(database, stored, values)
    workspace_id = database.workspace_id
    manager = _is_manager(user, workspace_id) and (
        source == RecordActivity.Source.USER or decision
    )
    if manager:
        _manager_write(user, database, record, values, stored, incoming)
    else:
        reject_member_reason_write(record, values)
        _reject_member_return_write(database, record, values)
        _reject_member_cancel_write(database, record, values, stored)
        _member_write(user, database, record, values, stored, incoming)


def reject_member_approval_delete(user, record: Record) -> None:
    if record.database.slug not in APPROVAL_SLUGS:
        return
    workspace_id = record.database.workspace_id
    if _is_manager(user, workspace_id):
        return
    stored = _stored_state(record)
    label = APPROVAL_LABELS[record.database.slug]
    if stored.status == APPROVED:
        raise HttpError(403, f"승인된 {label}은 삭제할 수 없습니다. 관리자에게 요청하세요.")
    if stored.employee_ids and _self_id(user, workspace_id) not in stored.employee_ids:
        raise HttpError(403, f"본인 {label}만 삭제할 수 있습니다.")


def reset_approval_copy(database: Database, values: dict[str, Any]) -> None:
    """신청을 복제하면 승인 상태·승인자·반려 사유는 가져오지 않고 새 신청으로 둡니다."""
    if database.slug not in APPROVAL_SLUGS:
        return
    for slug in ("approval_status", "approver", REJECT_REASON_SLUG, RETURNED_AT_SLUG, *CANCEL_SLUGS):
        if slug in values:
            values[slug] = None


def _reject_member_return_write(database: Database, record: Record | None, values: dict[str, Any]) -> None:
    if database.slug != TRIP_SLUG or RETURNED_AT_SLUG not in values:
        return
    if _clock_changed(record, RETURNED_AT_SLUG, values[RETURNED_AT_SLUG]):
        raise HttpError(403, "출장 복귀 시각은 직접 수정할 수 없습니다. 출장 복귀 버튼을 쓰세요.")


def _reject_member_cancel_write(
    database: Database, record: Record | None, values: dict[str, Any], stored: ApprovalState
) -> None:
    """출장 취소와 취소 요청은 취소 버튼(approval.trip_cancel)으로만 합니다. 표에서 그대로 다시 보낸 값은 통과합니다."""
    if database.slug != TRIP_SLUG:
        return
    if stored.status == CANCELLED:
        raise HttpError(403, "취소된 출장 신청은 수정할 수 없습니다.")
    props = {prop.slug: prop for prop in database.properties.filter(slug__in=CANCEL_SLUGS)}
    for slug in CANCEL_SLUGS:
        if slug not in values:
            continue
        if slug == CANCEL_STATUS_SLUG:
            changed = _option(props.get(slug), values[slug]) != stored_reason(record, slug)
        else:
            changed = clean_reason(values[slug]) != stored_reason(record, slug)
        if changed:
            raise HttpError(403, "출장 취소는 출장 상세의 취소 버튼이나 취소 요청으로 합니다.")


def _member_write(
    user,
    database: Database,
    record: Record | None,
    values: dict[str, Any],
    stored: ApprovalState,
    incoming: ApprovalState,
) -> None:
    label = APPROVAL_LABELS[database.slug]
    workspace_id = database.workspace_id
    if stored.status == APPROVED:
        raise HttpError(403, f"승인된 {label}은 수정할 수 없습니다.")
    self_id = _self_employee_id(user, workspace_id)
    if stored.employee_ids and self_id not in stored.employee_ids:
        raise HttpError(403, f"본인 {label}만 수정할 수 있습니다.")
    requester = requester_slug(database.slug)
    if requester in values and incoming.employee_ids != [self_id]:
        raise HttpError(403, f"본인 {label}만 신청할 수 있습니다.")
    if incoming.status not in {"", WAITING} and incoming.status != stored.status:
        raise HttpError(403, f"{label} 승인 상태는 관리자만 바꿀 수 있습니다.")
    if incoming.approver_ids != stored.approver_ids:
        raise HttpError(403, "승인자는 관리자만 지정할 수 있습니다.")
    if not stored.employee_ids and _has_property(database, requester):
        values[requester] = [self_id]
    values["approval_status"] = WAITING
    if stored.status != WAITING and record is not None:
        _notify_managers(user, workspace_id, record, label)


def _manager_write(
    user,
    database: Database,
    record: Record | None,
    values: dict[str, Any],
    stored: ApprovalState,
    incoming: ApprovalState,
) -> None:
    workspace_id = database.workspace_id
    if not incoming.status:
        values["approval_status"] = WAITING
        incoming.status = WAITING
    if incoming.status == APPROVED and stored.status != APPROVED:
        if "approver" not in values and not incoming.approver_ids:
            approver = _self_id(user, workspace_id)
            if approver is not None and _has_property(database, "approver"):
                values["approver"] = [approver]
    decided = incoming.status in {APPROVED, REJECTED, CANCELLED} and incoming.status != stored.status
    if decided and record is not None:
        _notify_requester(
            user,
            workspace_id,
            record,
            incoming,
            APPROVAL_LABELS[database.slug],
            incoming_reason(record, values),
        )


def _has_property(database: Database, slug: str) -> bool:
    return database.properties.filter(slug=slug).exists()


def _stored_state(record: Record | None) -> ApprovalState:
    state = ApprovalState()
    if record is None or record.pk is None:
        return state
    requester = requester_slug(record.database.slug)
    rows = PropertyValue.objects.filter(
        record=record,
        property__slug__in=(requester, "approval_status", "approver"),
    ).values_list("property__slug", "text_value", "json_value")
    for slug, text, json_value in rows:
        if slug == requester:
            state.employee_ids = _safe_ids(json_value)
        elif slug == "approver":
            state.approver_ids = _safe_ids(json_value)
        elif slug == "approval_status":
            state.status = str(text or "").strip()
    return state


def _incoming_state(database: Database, stored: ApprovalState, values: dict[str, Any]) -> ApprovalState:
    props = {prop.slug: prop for prop in database.properties.all()}
    state = ApprovalState(
        employee_ids=list(stored.employee_ids),
        status=stored.status,
        approver_ids=list(stored.approver_ids),
    )
    requester = requester_slug(database.slug)
    if requester in values:
        state.employee_ids = _employee_ids(values[requester])
    if "approver" in values:
        state.approver_ids = _employee_ids(values["approver"])
    if "approval_status" in values:
        state.status = _option(props.get("approval_status"), values["approval_status"])
    return state


def _metadata(kind: str, workspace_id: int, record: Record) -> dict[str, Any]:
    return {
        "kind": kind,
        "workspace_id": workspace_id,
        "record_id": record.id,
        "database_slug": record.database.slug,
    }


def _notify_managers(user, workspace_id: int, record: Record, label: str) -> None:
    try:
        from notification.utils import make_notification_sync
    except Exception:
        return
    name = str(getattr(user, "name", "") or "").strip() or str(getattr(user, "email", "") or "멤버")
    message = f"{name}님이 {label}을 올렸습니다. ({record.title})"
    managers = WorkspaceMember.objects.filter(
        workspace_id=workspace_id,
        role__in=[WorkspaceMember.Role.OWNER, WorkspaceMember.Role.ADMIN],
    ).select_related("user")
    for membership in managers:
        if membership.user_id == user.id:
            continue
        try:
            make_notification_sync(membership.user, message, _metadata("approval", workspace_id, record))
        except Exception:
            continue


def _notify_requester(
    user,
    workspace_id: int,
    record: Record,
    state: ApprovalState,
    label: str,
    reason: str = "",
) -> None:
    if len(state.employee_ids) != 1:
        return
    try:
        from employee.employment import linked_user
        from notification.utils import make_notification_sync
    except Exception:
        return
    employee = Record.objects.filter(id=state.employee_ids[0]).first()
    if employee is None:
        return
    target = linked_user(employee)
    if target is None or target.id == user.id:
        return
    message = with_reason(f"{label}이 {state.status}되었습니다. ({record.title})", state.status, reason)
    metadata = {**_metadata("approval_decision", workspace_id, record), "decision": state.status}
    if state.status == REJECTED and reason:
        metadata["reason"] = reason
    try:
        make_notification_sync(target, message, metadata)
    except Exception:
        return
