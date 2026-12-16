from datetime import date
from decimal import Decimal
from typing import Any

from django.db import transaction
from django.utils import timezone
from ninja.errors import HttpError

from approval.reasons import REJECT_REASON_SLUG, decision_values
from assistant.agent import find_self_employee
from leave.balance import (
    APPROVED,
    DEDUCTIBLE,
    LEAVE_SLUG,
    WAITING,
    as_date,
    as_decimal,
    count_days,
    employee_balance,
    employee_record,
    employees_database,
    format_days,
    is_resigned,
    shortage_message,
)
from leave.guard import ensure_leave_properties
from leave.models import LeaveGrant, LeavePolicy
from workspace.models import Record, RecordActivity, WorkspaceMember
from workspace.page_access import unrestricted
from workspace.utils import (
    accessible_databases,
    create_record,
    export_values,
    get_membership,
    update_record,
)

_MANAGER_ROLES = {WorkspaceMember.Role.OWNER, WorkspaceMember.Role.ADMIN}
_REQUIRED_SLUGS = frozenset({"employee", "start_date", "end_date"})


@unrestricted()
def my_balance(user, workspace_id: int, employee_id: int | None, as_of: date | None) -> dict[str, Any]:
    get_membership(user, workspace_id)
    if employee_id is None:
        employee = _self_record(user, workspace_id)
    else:
        employee = employee_record(workspace_id, employee_id)
        if not _is_manager(user, workspace_id) and _self_id(user, workspace_id) != employee.id:
            raise HttpError(403, "다른 임직원의 연차는 관리자만 볼 수 있습니다.")
    return employee_balance(workspace_id, employee, as_of or _today()).as_dict()


@unrestricted()
def all_balances(user, workspace_id: int, as_of: date | None) -> list[dict[str, Any]]:
    _require_manager(user, workspace_id, "전체 연차는 관리자만 볼 수 있습니다.")
    employees = employees_database(workspace_id)
    from employee.employment import resigned_record_ids

    records = list(Record.objects.filter(database=employees).order_by("title", "id"))
    resigned = resigned_record_ids(employees, [record.id for record in records])
    moment = as_of or _today()
    return [
        employee_balance(workspace_id, record, moment).as_dict()
        for record in records
        if record.id not in resigned
    ]


@unrestricted()
def request_leave(
    user,
    workspace_id: int,
    leave_type: str,
    start_date: date,
    end_date: date | None,
    reason: str,
    source: str = RecordActivity.Source.USER,
) -> dict[str, Any]:
    database = _leave_database(user, workspace_id)
    employee = _self_record(user, workspace_id)
    leave_type = str(leave_type or "").strip()
    if not leave_type:
        raise HttpError(400, "휴가유형이 필요합니다.")
    end = end_date or start_date
    days = count_days(leave_type, start_date, end)
    with transaction.atomic():
        if leave_type in DEDUCTIBLE:
            Record.objects.select_for_update().filter(id=employee.id).first()
            balance = employee_balance(workspace_id, employee, start_date)
            shortage = shortage_message(balance.available_days, days)
            if shortage:
                raise HttpError(409, shortage)
        values: dict[str, Any] = {
            "employee": [employee.id],
            "leave_type": leave_type,
            "start_date": start_date.isoformat(),
            "end_date": end.isoformat(),
            "days": days,
            "approval_status": WAITING,
        }
        if str(reason or "").strip():
            if "reason" not in _slugs(database):
                raise HttpError(400, "휴가 데이터베이스에 사유 속성이 없습니다.")
            values["reason"] = str(reason).strip()
        title = f"{start_date:%Y.%m.%d} {employee.title} {leave_type}"
        saved = create_record(
            user,
            database.id,
            {"title": title, "values": values},
            source,
        )
    return _result(workspace_id, saved)


@unrestricted()
def preview_leave(
    user,
    workspace_id: int,
    leave_type: str,
    start_date: date,
    end_date: date | None,
) -> dict[str, Any]:
    """신청 전에 본인 휴가의 사용일수와 신청 뒤 남는 일수를 계산합니다. 아무것도 저장하지 않습니다.

    일수 오류(400)와 잔여 부족 문구는 신청(request_leave)과 같습니다.
    """
    database = _leave_database(user, workspace_id)
    employee = _self_record(user, workspace_id)
    leave_type = str(leave_type or "").strip()
    if not leave_type:
        raise HttpError(400, "휴가유형이 필요합니다.")
    prop = database.properties.filter(slug="leave_type").first()
    if prop is not None:
        leave_type = _known_option(prop, leave_type)
    end = end_date or start_date
    days = count_days(leave_type, start_date, end)
    deductible = leave_type in DEDUCTIBLE
    balance = None
    available_after = None
    message = ""
    if deductible:
        found = employee_balance(workspace_id, employee, start_date)
        balance = found.as_dict()
        available_after = found.available_days - days
        message = shortage_message(found.available_days, days)
    return {
        "leave_type": leave_type,
        "start_date": start_date,
        "end_date": end,
        "days": days,
        "deductible": deductible,
        "balance": balance,
        "available_after": available_after,
        "can_request": not message,
        "message": message,
    }


def _known_option(prop, raw: str) -> str:
    from workspace.utils import match_option_name

    name = match_option_name(prop, raw)
    if name is None:
        raise HttpError(400, f"{prop.name}에 없는 값입니다.")
    return name


@unrestricted()
def decide_leave(
    user,
    workspace_id: int,
    record_id: int,
    decision: str,
    source: str = RecordActivity.Source.USER,
    reason: str = "",
) -> dict[str, Any]:
    """관리자가 휴가를 승인·반려합니다. MCP에서 불러도 관리자 확인 뒤 결정 경로로 저장합니다.

    반려하면서 reason을 주면 반려사유 칸에 남기고, 승인하면 남아 있던 반려사유를 비웁니다.
    """
    database = _leave_database(user, workspace_id)
    _require_manager(user, workspace_id, "관리자만 휴가를 승인할 수 있습니다.")
    if decision not in {APPROVED, "반려"}:
        raise HttpError(400, "승인 또는 반려만 선택할 수 있습니다.")
    with transaction.atomic():
        record = (
            Record.objects.select_for_update()
            .filter(id=record_id, database=database)
            .first()
        )
        if record is None:
            raise HttpError(404, "휴가 기록을 찾을 수 없습니다.")
        current = _text(export_values(record).get("approval_status"))
        if current != WAITING:
            raise HttpError(409, "대기 중인 휴가만 승인하거나 반려할 수 있습니다.")
        values: dict[str, Any] = {"approval_status": decision}
        values.update(decision_values(record, decision, reason))
        saved = update_record(
            user,
            record.id,
            {"values": values},
            source,
            manager_decision=True,
        )
    return _result(workspace_id, saved)


def get_policy(user, workspace_id: int) -> dict[str, Any]:
    get_membership(user, workspace_id)
    policy = LeavePolicy.objects.filter(workspace_id=workspace_id).first()
    if policy is None:
        return {"workspace_id": workspace_id, "basis": LeavePolicy.Basis.HIRE_DATE, "updated_at": None}
    return _policy(policy)


def set_policy(user, workspace_id: int, basis: str) -> dict[str, Any]:
    _require_manager(user, workspace_id, "연차 기준은 관리자만 바꿀 수 있습니다.")
    if basis not in LeavePolicy.Basis.values:
        raise HttpError(400, "연차 기준은 hire_date 또는 fiscal_year입니다.")
    policy, _created = LeavePolicy.objects.update_or_create(
        workspace_id=workspace_id,
        defaults={"basis": basis, "updated_by": user},
    )
    return _policy(policy)


def grant_leave(
    user,
    workspace_id: int,
    employee_id: int,
    days: Decimal,
    reason: str,
    granted_on: date | None,
) -> LeaveGrant:
    _require_manager(user, workspace_id, "휴가 부여는 관리자만 할 수 있습니다.")
    if days <= 0 or (days * 2) != (days * 2).to_integral_value():
        raise HttpError(400, "부여 일수는 0.5일 단위의 양수입니다.")
    employee = employee_record(workspace_id, employee_id)
    if is_resigned(employees_database(workspace_id), employee.id):
        raise HttpError(400, "퇴사한 임직원에게는 휴가를 줄 수 없습니다.")
    grant = LeaveGrant.objects.create(
        workspace_id=workspace_id,
        employee=employee,
        days=days,
        reason=str(reason or "").strip(),
        granted_on=granted_on or _today(),
        granted_by=user,
    )
    _notify_grant(user, workspace_id, employee, grant)
    return grant


@unrestricted()
def list_grants(user, workspace_id: int, employee_id: int | None) -> list[LeaveGrant]:
    get_membership(user, workspace_id)
    manager = _is_manager(user, workspace_id)
    if employee_id is None:
        if not manager:
            employee_id = _self_record(user, workspace_id).id
    elif not manager and _self_id(user, workspace_id) != employee_id:
        raise HttpError(403, "다른 임직원의 부여 내역은 관리자만 볼 수 있습니다.")
    grants = LeaveGrant.objects.filter(workspace_id=workspace_id)
    if employee_id is not None:
        grants = grants.filter(employee_id=employee_id)
    return list(grants.order_by("-granted_on", "-id"))


def cancel_grant(user, workspace_id: int, grant_id: int) -> None:
    _require_manager(user, workspace_id, "휴가 부여 취소는 관리자만 할 수 있습니다.")
    grant = LeaveGrant.objects.filter(id=grant_id, workspace_id=workspace_id).first()
    if grant is None:
        raise HttpError(404, "부여 내역을 찾을 수 없습니다.")
    grant.delete()


def _leave_database(user, workspace_id: int):
    get_membership(user, workspace_id)
    database = (
        accessible_databases(user)
        .filter(workspace_id=workspace_id, slug=LEAVE_SLUG)
        .first()
    )
    if database is None:
        raise HttpError(400, "휴가 데이터베이스가 없습니다.")
    if not _REQUIRED_SLUGS <= _slugs(database):
        raise HttpError(400, "휴가 데이터베이스에 필요한 속성이 없습니다.")
    ensure_leave_properties(database)
    return database


def _slugs(database) -> set[str]:
    return set(database.properties.values_list("slug", flat=True))


def _self_record(user, workspace_id: int) -> Record:
    found = find_self_employee(user, workspace_id)
    if found.get("found"):
        return employee_record(workspace_id, int(found["id"]))
    if found.get("matches"):
        raise HttpError(400, "임직원 기록이 여러 건입니다.")
    raise HttpError(400, "임직원 기록이 없습니다.")


def _self_id(user, workspace_id: int) -> int | None:
    found = find_self_employee(user, workspace_id)
    if found.get("found"):
        return int(found["id"])
    return None


def _is_manager(user, workspace_id: int) -> bool:
    return get_membership(user, workspace_id).role in _MANAGER_ROLES


def _require_manager(user, workspace_id: int, message: str) -> None:
    if not _is_manager(user, workspace_id):
        raise HttpError(403, message)


def _policy(policy: LeavePolicy) -> dict[str, Any]:
    return {
        "workspace_id": policy.workspace_id,
        "basis": policy.basis,
        "updated_at": policy.updated_at,
    }


def _result(workspace_id: int, saved: dict[str, Any]) -> dict[str, Any]:
    leave = _leave_view(saved)
    balance = None
    if leave["employee_id"] is not None:
        employee = Record.objects.filter(id=leave["employee_id"]).first()
        if employee is not None:
            as_of = leave["start_date"] or _today()
            balance = employee_balance(workspace_id, employee, as_of).as_dict()
    return {"leave": leave, "balance": balance}


def _leave_view(saved: dict[str, Any]) -> dict[str, Any]:
    values = saved.get("values") or {}
    employee = _first_card(values.get("employee"))
    approver = _first_card(values.get("approver"))
    return {
        "record_id": int(saved["id"]),
        "title": str(saved.get("title") or ""),
        "employee_id": employee[0],
        "employee_title": employee[1],
        "leave_type": _text(values.get("leave_type")),
        "start_date": as_date(values.get("start_date")),
        "end_date": as_date(values.get("end_date")),
        "days": as_decimal(values.get("days")),
        "approval_status": _text(values.get("approval_status")),
        "reason": _text(values.get("reason")),
        "reject_reason": _text(values.get(REJECT_REASON_SLUG)),
        "approver_id": approver[0],
        "approver_title": approver[1],
    }


def _first_card(raw: Any) -> tuple[int | None, str]:
    if isinstance(raw, list) and raw and isinstance(raw[0], dict) and raw[0].get("id") is not None:
        return int(raw[0]["id"]), str(raw[0].get("title") or "")
    return None, ""


def _text(raw: Any) -> str:
    if isinstance(raw, dict):
        raw = raw.get("name")
    if raw is None:
        return ""
    return str(raw).strip()


def _today() -> date:
    current = timezone.now()
    if timezone.is_aware(current):
        current = timezone.make_naive(current)
    return current.date()


def _notify_grant(user, workspace_id: int, employee: Record, grant: LeaveGrant) -> None:
    try:
        from employee.employment import linked_user
        from notification.utils import make_notification_sync
    except Exception:
        return
    target = linked_user(employee)
    if target is None or target.id == user.id:
        return
    message = f"휴가 {format_days(grant.days)}일이 추가로 부여되었습니다."
    if grant.reason:
        message = f"{message} ({grant.reason})"
    metadata = {"kind": "leave_grant", "workspace_id": workspace_id, "grant_id": grant.id}
    try:
        make_notification_sync(target, message, metadata)
    except Exception:
        return
