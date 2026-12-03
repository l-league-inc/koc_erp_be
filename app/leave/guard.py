"""휴가(leave) 레코드 저장 규칙입니다.

표 편집, 전용 API, 에이전트, MCP 모두 같은 레코드 저장 경로를 타므로 여기서 한 번에 막습니다.

- 멤버(또는 사람이 아닌 경로): 본인 휴가만 쓸 수 있습니다. 승인상태는 늘 대기가 되고,
  승인된 휴가는 고칠 수 없습니다. 연차·반차는 서버가 사용일수를 다시 세고
  신청 가능 일수(잔여 − 대기)를 넘으면 거절합니다.
- 관리자·소유자(사용자 화면): 무엇이든 고칠 수 있습니다. 연차·반차를 승인할 때는
  잔여(총연차 − 사용)를 넘으면 거절합니다.
"""

from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Any

from ninja.errors import HttpError

from approval.reasons import (
    REJECT_REASON_SLUG,
    ensure_reason_property,
    incoming_reason,
    reject_member_reason_write,
    with_reason,
)
from attendance.guard import _employee_ids, _is_manager, _self_employee_id
from leave.balance import (
    AM_HALF,
    ANNUAL,
    APPROVED,
    DEDUCTIBLE,
    HALF,
    LEAVE_SLUG,
    PM_HALF,
    REJECTED,
    WAITING,
    as_date,
    as_decimal,
    count_days,
    employee_balance,
    ensure_property,
    format_days,
    shortage_message,
)
from workspace.models import Database, Property, PropertyValue, Record, RecordActivity, WorkspaceMember

_GUARDED_SLUGS = frozenset(
    {"employee", "approval_status", "leave_type", "days", "start_date", "end_date", "approver"}
)
STATUS_OPTIONS = (
    {"id": "waiting", "name": WAITING, "color": "gray"},
    {"id": "approved", "name": APPROVED, "color": "green"},
    {"id": "rejected", "name": REJECTED, "color": "red"},
)
TYPE_OPTIONS = (
    {"id": "annual", "name": ANNUAL, "color": "blue"},
    {"id": "half_am", "name": AM_HALF, "color": "purple"},
    {"id": "half_pm", "name": PM_HALF, "color": "pink"},
    {"id": "half", "name": HALF, "color": "purple"},
)


@dataclass
class LeaveState:
    employee_ids: list[int]
    status: str
    leave_type: str
    days: Decimal | None
    start_date: date | None
    end_date: date | None
    approver_ids: list[int]

    def key(self) -> tuple:
        return (
            tuple(self.employee_ids),
            self.status,
            self.leave_type,
            self.days,
            self.start_date,
            self.end_date,
            tuple(self.approver_ids),
        )


def ensure_leave_properties(database: Database) -> None:
    """승인상태·휴가유형 선택지와 사용일수 속성이 없으면 붙입니다."""
    if database.slug != LEAVE_SLUG:
        return
    ensure_property(database, "days", "사용일수", Property.Type.NUMBER, {})
    status = ensure_property(
        database,
        "approval_status",
        "승인상태",
        Property.Type.STATUS,
        {"options": [dict(option) for option in STATUS_OPTIONS]},
    )
    leave_type = ensure_property(
        database,
        "leave_type",
        "휴가유형",
        Property.Type.SELECT,
        {"options": [dict(option) for option in TYPE_OPTIONS]},
    )
    _add_options(status, STATUS_OPTIONS)
    _add_options(leave_type, TYPE_OPTIONS)
    ensure_reason_property(database)


def guard_leave_write(
    user,
    database: Database,
    values: dict[str, Any],
    record: Record | None = None,
    *,
    source: str = "",
    decision: bool = False,
) -> None:
    """휴가 레코드에 들어갈 값을 확인하고, 승인상태·사용일수를 맞춥니다.

    decision=True는 관리자 확인을 마친 전용 결정 서비스(승인·반려)만 넘깁니다.
    """
    if database.slug != LEAVE_SLUG or values is None:
        return
    if REJECT_REASON_SLUG in values and not (
        _is_manager(user, database.workspace_id)
        and (source == RecordActivity.Source.USER or decision)
    ):
        reject_member_reason_write(record, values)
    stored = _stored_state(record)
    is_new = not any(stored.key()[:-1]) and not stored.approver_ids
    if not (_GUARDED_SLUGS & values.keys()) and not is_new:
        return
    ensure_leave_properties(database)
    incoming = _incoming_state(database, stored, values)
    if incoming.key() == stored.key() and not is_new:
        return
    workspace_id = database.workspace_id
    manager = _is_manager(user, workspace_id) and (
        source == RecordActivity.Source.USER or decision
    )
    if manager:
        _manager_write(user, workspace_id, record, values, stored, incoming, is_new)
    else:
        _member_write(user, workspace_id, record, values, stored, incoming, is_new)


def reject_member_leave_delete(user, record: Record) -> None:
    if record.database.slug != LEAVE_SLUG:
        return
    workspace_id = record.database.workspace_id
    if _is_manager(user, workspace_id):
        return
    stored = _stored_state(record)
    if stored.status == APPROVED:
        raise HttpError(403, "승인된 휴가는 삭제할 수 없습니다. 관리자에게 요청하세요.")
    if stored.employee_ids and _self_id(user, workspace_id) not in stored.employee_ids:
        raise HttpError(403, "본인 휴가만 삭제할 수 있습니다.")


def _member_write(
    user,
    workspace_id: int,
    record: Record | None,
    values: dict[str, Any],
    stored: LeaveState,
    incoming: LeaveState,
    is_new: bool,
) -> None:
    if stored.status == APPROVED:
        raise HttpError(403, "승인된 휴가는 수정할 수 없습니다.")
    self_id = _self_employee_id(user, workspace_id)
    if incoming.employee_ids != [self_id]:
        raise HttpError(403, "본인 휴가만 신청할 수 있습니다.")
    if incoming.status not in {"", WAITING} and incoming.status != stored.status:
        raise HttpError(403, "휴가 승인 상태는 관리자만 바꿀 수 있습니다.")
    if incoming.approver_ids != stored.approver_ids:
        raise HttpError(403, "승인자는 관리자만 지정할 수 있습니다.")
    values["approval_status"] = WAITING
    incoming.status = WAITING
    if "employee" not in values:
        values["employee"] = [self_id]
    if incoming.leave_type in DEDUCTIBLE:
        _settle_days(values, incoming, recount=True)
        _require_available(workspace_id, record, incoming)
    else:
        _settle_days(values, incoming, recount="days" not in values)
    changed = is_new or (
        incoming.days,
        incoming.start_date,
        incoming.end_date,
        incoming.leave_type,
    ) != (stored.days, stored.start_date, stored.end_date, stored.leave_type) or stored.status != WAITING
    if changed and record is not None:
        _notify_managers(user, workspace_id, record, incoming)


def _manager_write(
    user,
    workspace_id: int,
    record: Record | None,
    values: dict[str, Any],
    stored: LeaveState,
    incoming: LeaveState,
    is_new: bool,
) -> None:
    if not incoming.status and (is_new or stored.status):
        values["approval_status"] = WAITING
        incoming.status = WAITING
    if incoming.start_date is not None:
        recount = "days" not in values and (
            is_new
            or incoming.start_date != stored.start_date
            or incoming.end_date != stored.end_date
            or incoming.leave_type != stored.leave_type
        )
        _settle_days(values, incoming, recount=recount)
    if incoming.status == APPROVED and incoming.leave_type in DEDUCTIBLE:
        moved = (
            incoming.status != stored.status
            or incoming.days != stored.days
            or incoming.start_date != stored.start_date
            or incoming.leave_type != stored.leave_type
            or incoming.employee_ids != stored.employee_ids
        )
        if moved:
            _require_remaining(workspace_id, record, incoming)
    if incoming.status == APPROVED and stored.status != APPROVED:
        if "approver" not in values and not incoming.approver_ids:
            approver = _self_id(user, workspace_id)
            if approver is not None and _has_property(record, "approver"):
                values["approver"] = [approver]
    if incoming.status in {APPROVED, REJECTED} and incoming.status != stored.status and record is not None:
        _notify_requester(user, workspace_id, record, incoming, incoming_reason(record, values))


def _settle_days(values: dict[str, Any], state: LeaveState, *, recount: bool) -> None:
    if state.start_date is None:
        if state.leave_type in DEDUCTIBLE:
            raise HttpError(400, "휴가 시작일이 필요합니다.")
        return
    if state.end_date is None:
        state.end_date = state.start_date
        values["end_date"] = state.start_date.isoformat()
    if not recount and state.days is not None:
        if state.days <= 0:
            raise HttpError(400, "사용일수는 0보다 커야 합니다.")
        return
    days = count_days(state.leave_type, state.start_date, state.end_date)
    state.days = days
    values["days"] = days


def _require_available(workspace_id: int, record: Record | None, state: LeaveState) -> None:
    balance = _balance(workspace_id, record, state)
    if balance is None or state.days is None:
        return
    shortage = shortage_message(balance.available_days, state.days)
    if shortage:
        raise HttpError(409, shortage)


def _require_remaining(workspace_id: int, record: Record | None, state: LeaveState) -> None:
    balance = _balance(workspace_id, record, state)
    if balance is None or state.days is None:
        return
    if state.days > balance.remaining_days:
        raise HttpError(
            409,
            f"남은 연차가 부족해 승인할 수 없습니다. 잔여 {format_days(balance.remaining_days)}일, "
            f"신청 {format_days(state.days)}일입니다.",
        )


def _balance(workspace_id: int, record: Record | None, state: LeaveState):
    if len(state.employee_ids) != 1 or state.start_date is None:
        return None
    # 같은 임직원의 휴가 저장을 줄 세워 잔여를 두 번 쓰지 않게 합니다.
    employee = (
        Record.objects.select_for_update()
        .filter(id=state.employee_ids[0], database__workspace_id=workspace_id)
        .first()
    )
    if employee is None:
        return None
    return employee_balance(
        workspace_id,
        employee,
        state.start_date,
        exclude_record_id=None if record is None else record.id,
    )


def _stored_state(record: Record | None) -> LeaveState:
    empty = LeaveState([], "", "", None, None, None, [])
    if record is None or record.pk is None:
        return empty
    rows = PropertyValue.objects.filter(
        record=record,
        property__slug__in=tuple(_GUARDED_SLUGS),
    ).values_list("property__slug", "text_value", "number_value", "date_start", "json_value")
    for slug, text, number, start, json_value in rows:
        if slug == "employee":
            empty.employee_ids = _safe_ids(json_value)
        elif slug == "approver":
            empty.approver_ids = _safe_ids(json_value)
        elif slug == "approval_status":
            empty.status = str(text or "").strip()
        elif slug == "leave_type":
            empty.leave_type = str(text or "").strip()
        elif slug == "days":
            empty.days = None if number is None else Decimal(number).normalize()
        elif slug == "start_date":
            empty.start_date = as_date(start)
        elif slug == "end_date":
            empty.end_date = as_date(start)
    return empty


def _incoming_state(database: Database, stored: LeaveState, values: dict[str, Any]) -> LeaveState:
    props = {prop.slug: prop for prop in database.properties.all()}
    state = LeaveState(
        employee_ids=list(stored.employee_ids),
        status=stored.status,
        leave_type=stored.leave_type,
        days=stored.days,
        start_date=stored.start_date,
        end_date=stored.end_date,
        approver_ids=list(stored.approver_ids),
    )
    if "employee" in values:
        state.employee_ids = _employee_ids(values["employee"])
    if "approver" in values:
        state.approver_ids = _employee_ids(values["approver"])
    if "approval_status" in values:
        state.status = _option(props.get("approval_status"), values["approval_status"])
    if "leave_type" in values:
        state.leave_type = _option(props.get("leave_type"), values["leave_type"])
    if "days" in values:
        raw = values["days"]
        number = as_decimal(raw)
        if raw not in (None, "") and number is None:
            raise HttpError(400, "숫자 형식이 올바르지 않습니다.")
        state.days = None if number is None else number.normalize()
    if "start_date" in values:
        state.start_date = _date_value(values["start_date"])
    if "end_date" in values:
        state.end_date = _date_value(values["end_date"])
    return state


def _option(prop: Property | None, raw: Any) -> str:
    from workspace.utils import match_option_name

    if raw is None or raw == "" or raw == []:
        return ""
    if prop is None:
        return str(raw).strip()
    name = match_option_name(prop, raw)
    if name is None:
        raise HttpError(400, f"{prop.name}에 없는 값입니다.")
    return name


def _date_value(raw: Any) -> date | None:
    if raw is None or raw == "":
        return None
    parsed = as_date(raw)
    if parsed is None:
        from workspace.utils import _parse_datetime

        try:
            return _parse_datetime(raw.get("start") if isinstance(raw, dict) else raw).date()
        except HttpError:
            raise HttpError(400, "휴가 날짜 형식이 올바르지 않습니다.") from None
    return parsed


def _safe_ids(raw: Any) -> list[int]:
    try:
        return _employee_ids(raw)
    except HttpError:
        return []


def _self_id(user, workspace_id: int) -> int | None:
    try:
        return _self_employee_id(user, workspace_id)
    except HttpError:
        return None


def _has_property(record: Record | None, slug: str) -> bool:
    if record is None:
        return False
    return record.database.properties.filter(slug=slug).exists()


def _add_options(prop: Property, wanted: tuple[dict[str, str], ...]) -> None:
    if prop.type not in {Property.Type.SELECT, Property.Type.STATUS}:
        return
    options = list((prop.config or {}).get("options") or [])
    names = {str(item.get("name")) for item in options if isinstance(item, dict)}
    ids = {str(item.get("id")) for item in options if isinstance(item, dict)}
    changed = False
    for option in wanted:
        if option["name"] in names:
            continue
        added = dict(option)
        if added["id"] in ids:
            added["id"] = f"{added['id']}_{len(options) + 1}"
        options.append(added)
        changed = True
    if changed:
        prop.config = {**(prop.config or {}), "options": options}
        prop.save(update_fields=["config", "updated_at"])


def _describe(state: LeaveState) -> str:
    start = state.start_date.isoformat() if state.start_date else ""
    days = f" {format_days(state.days)}일" if state.days is not None else ""
    return f"{start} {state.leave_type or '휴가'}{days}".strip()


def _metadata(kind: str, workspace_id: int, record: Record) -> dict[str, Any]:
    return {
        "kind": kind,
        "workspace_id": workspace_id,
        "record_id": record.id,
        "database_slug": LEAVE_SLUG,
    }


def _notify_managers(user, workspace_id: int, record: Record, state: LeaveState) -> None:
    try:
        from notification.utils import make_notification_sync
    except Exception:
        return
    name = str(getattr(user, "name", "") or "").strip() or str(getattr(user, "email", "") or "멤버")
    message = f"{name}님이 휴가를 신청했습니다. ({_describe(state)})"
    managers = WorkspaceMember.objects.filter(
        workspace_id=workspace_id,
        role__in=[WorkspaceMember.Role.OWNER, WorkspaceMember.Role.ADMIN],
    ).select_related("user")
    for membership in managers:
        if membership.user_id == user.id:
            continue
        try:
            make_notification_sync(membership.user, message, _metadata("leave", workspace_id, record))
        except Exception:
            continue


def _notify_requester(user, workspace_id: int, record: Record, state: LeaveState, reason: str = "") -> None:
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
    message = with_reason(f"휴가가 {state.status}되었습니다. ({_describe(state)})", state.status, reason)
    metadata = {**_metadata("leave_decision", workspace_id, record), "decision": state.status}
    if state.status == REJECTED and reason:
        metadata["reason"] = reason
    try:
        make_notification_sync(target, message, metadata)
    except Exception:
        return


def reset_leave_copy(database: Database, values: dict[str, Any]) -> None:
    """휴가를 복제하면 승인 상태·승인자·반려 사유는 가져오지 않고 새 신청으로 둡니다."""
    if database.slug != LEAVE_SLUG:
        return
    for slug in ("approval_status", "approver", REJECT_REASON_SLUG):
        if slug in values:
            values[slug] = None
