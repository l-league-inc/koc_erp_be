from datetime import datetime
from decimal import Decimal, InvalidOperation
from typing import Any

from django.db import transaction
from django.utils import timezone
from ninja.errors import HttpError

from assistant.agent import find_self_employee
from workspace.models import Record, RecordActivity
from approval.guard import RETURNED_AT_SLUG, ensure_approval_properties
from approval.reasons import OVERTIME_REJECT_REASON_SLUG, decision_values
from attendance.guard import ensure_overtime_properties
from attendance.trip import today_trip, trip_database, trip_summary
from workspace.models import WorkspaceMember
from workspace.page_access import unrestricted
from workspace.utils import (
    accessible_databases,
    create_record,
    export_values,
    get_membership,
    get_record,
    query_records,
    update_record,
)

_REQUIRED_SLUGS = frozenset({"employee", "work_date", "check_in", "check_out"})


@unrestricted()
def today_status(user, workspace_id: int) -> dict[str, Any]:
    _attendance(user, workspace_id)
    employee = _employee(user, workspace_id)
    today = _moment().date().isoformat()
    row = _today_row(user, workspace_id, int(employee["id"]), today)
    return _status(employee, row, today, _own_trip(workspace_id, employee, today))


@unrestricted()
def clock_in(user, workspace_id: int, source: str = RecordActivity.Source.USER) -> dict[str, Any]:
    database, slugs = _attendance(user, workspace_id)
    employee = _employee(user, workspace_id)
    moment = _moment()
    today = moment.date().isoformat()
    stamp = moment.isoformat()
    with transaction.atomic():
        row = _today_row(user, workspace_id, int(employee["id"]), today)
        if row is None:
            values: dict[str, Any] = {
                "employee": [employee["id"]],
                "work_date": today,
                "check_in": stamp,
            }
            if "registered_at" in slugs:
                values["registered_at"] = stamp
            saved = create_record(
                user,
                database.id,
                {"title": f"{employee['title']} 출근", "values": values},
                source,
                clock=True,
            )
            return _status(employee, saved, today, _own_trip(workspace_id, employee, today))
        if _clock_text((row.get("values") or {}).get("check_in")):
            raise HttpError(409, "오늘 출근은 이미 있습니다.")
        saved = update_record(
            user,
            int(row["id"]),
            {"values": {"check_in": stamp}},
            source,
            clock=True,
        )
    return _status(employee, saved, today, _own_trip(workspace_id, employee, today))


@unrestricted()
def clock_out(user, workspace_id: int, source: str = RecordActivity.Source.USER) -> dict[str, Any]:
    _database, _slugs = _attendance(user, workspace_id)
    employee = _employee(user, workspace_id)
    moment = _moment()
    today = moment.date().isoformat()
    stamp = moment.isoformat()
    with transaction.atomic():
        row = _today_row(user, workspace_id, int(employee["id"]), today)
        values = (row or {}).get("values") or {}
        if row is None or not _clock_text(values.get("check_in")):
            raise HttpError(400, "출근 기록이 없습니다.")
        if _clock_text(values.get("check_out")):
            raise HttpError(409, "오늘 퇴근은 이미 있습니다.")
        saved = update_record(
            user,
            int(row["id"]),
            {"values": {"check_out": stamp}},
            source,
            clock=True,
        )
    return _status(employee, saved, today, _own_trip(workspace_id, employee, today))


@unrestricted()
def return_from_trip(user, workspace_id: int, source: str = RecordActivity.Source.USER) -> dict[str, Any]:
    """오늘 출장 중인 본인이 복귀한 시각을 지금으로 남깁니다.

    출장 행의 복귀시각에만 쓰고 근무 기록의 퇴근시각은 건드리지 않으므로 근무 중(in) 상태가 그대로입니다.
    출근한 뒤, 퇴근하기 전에만 됩니다. 반려되지 않은(대기·승인) 출장이면 기간 중 어느 날이든 한 번 남깁니다.
    """
    _attendance(user, workspace_id)
    employee = _employee(user, workspace_id)
    database = trip_database(workspace_id)
    if database is None:
        raise HttpError(400, "출장 데이터베이스가 없습니다.")
    moment = _moment()
    today = moment.date().isoformat()
    with transaction.atomic():
        row = _today_row(user, workspace_id, int(employee["id"]), today)
        values = (row or {}).get("values") or {}
        if row is None or not _clock_text(values.get("check_in")):
            raise HttpError(400, "출근 기록이 없습니다.")
        if _clock_text(values.get("check_out")):
            raise HttpError(409, "오늘 퇴근은 이미 있습니다.")
        trip = today_trip(database, int(employee["id"]), today)
        if trip is None:
            raise HttpError(400, "오늘 진행 중인 출장 신청이 없습니다.")
        locked = Record.objects.select_for_update().get(id=trip["record_id"])
        current = trip_summary(locked)
        if current is not None and current["returned_at"]:
            raise HttpError(409, "출장 복귀는 이미 기록했습니다.")
        ensure_approval_properties(database)
        update_record(
            user,
            locked.id,
            {"values": {RETURNED_AT_SLUG: moment.isoformat()}},
            source,
            clock=True,
        )
    return _status(employee, row, today, trip_summary(locked))


@unrestricted()
def request_overtime(
    user,
    workspace_id: int,
    minutes: int,
    reason: str,
    source: str = RecordActivity.Source.USER,
) -> dict[str, Any]:
    if isinstance(minutes, bool) or not isinstance(minutes, int) or minutes < 1 or minutes > 12 * 60:
        raise HttpError(400, "야근 시간은 1분 이상 720분 이하입니다.")
    database, _slugs = _attendance(user, workspace_id)
    employee = _employee(user, workspace_id)
    moment = _moment()
    today = moment.date().isoformat()
    with transaction.atomic():
        row = _today_row(user, workspace_id, int(employee["id"]), today)
        values = (row or {}).get("values") or {}
        if row is None or not _clock_text(values.get("check_in")):
            raise HttpError(400, "출근 기록이 없습니다.")
        ensure_overtime_properties(database)
        saved = update_record(
            user,
            int(row["id"]),
            {"values": {"overtime_minutes": minutes, "overtime_reason": reason}},
            source,
        )
    return _status(employee, saved, today, _own_trip(workspace_id, employee, today))


@unrestricted()
def decide_overtime(
    user,
    workspace_id: int,
    record_id: int,
    decision: str,
    source: str = RecordActivity.Source.USER,
    reason: str = "",
) -> dict[str, Any]:
    """관리자가 야근을 승인·반려합니다. MCP에서 불러도 관리자 확인 뒤 결정 경로로 저장합니다.

    반려하면서 reason을 주면 야근반려사유 칸에 남기고, 승인하면 남아 있던 사유를 비웁니다.
    """
    database, slugs = _attendance(user, workspace_id)
    membership = get_membership(user, workspace_id)
    if membership.role not in {WorkspaceMember.Role.OWNER, WorkspaceMember.Role.ADMIN}:
        raise HttpError(403, "관리자만 야근을 승인할 수 있습니다.")
    if decision not in {"승인", "반려"}:
        raise HttpError(400, "승인 또는 반려만 선택할 수 있습니다.")
    record = get_record(user, record_id)
    if record.database_id != database.id:
        raise HttpError(404, "근무 기록을 찾을 수 없습니다.")
    current = export_values(record)
    if _minutes_value(current.get("overtime_minutes")) is None:
        raise HttpError(400, "야근 신청이 없습니다.")
    ensure_overtime_properties(database)
    payload: dict[str, Any] = {"overtime_status": decision}
    payload.update(decision_values(record, decision, reason, OVERTIME_REJECT_REASON_SLUG))
    if decision == "승인" and "confirmed_by" in slugs:
        approver = find_self_employee(user, workspace_id)
        if approver.get("found"):
            payload["confirmed_by"] = [int(approver["id"])]
    saved = update_record(
        user,
        record.id,
        {"values": payload},
        source,
        manager_decision=True,
    )
    cards = (saved.get("values") or {}).get("employee") or []
    if not cards or not isinstance(cards[0], dict):
        raise HttpError(400, "임직원 기록이 없습니다.")
    employee = {"id": int(cards[0]["id"]), "title": str(cards[0].get("title") or "")}
    return _status(employee, saved, _date_text((saved.get("values") or {}).get("work_date")) or "")


def _attendance(user, workspace_id: int):
    get_membership(user, workspace_id)
    database = (
        accessible_databases(user)
        .filter(workspace_id=workspace_id, slug="attendance")
        .first()
    )
    if database is None:
        raise HttpError(400, "근무 기록 데이터베이스가 없습니다.")
    slugs = set(database.properties.values_list("slug", flat=True))
    if not _REQUIRED_SLUGS <= slugs:
        raise HttpError(400, "근무 기록에 필요한 속성이 없습니다.")
    return database, slugs


def _employee(user, workspace_id: int) -> dict[str, Any]:
    found = find_self_employee(user, workspace_id)
    if found.get("found"):
        return {"id": int(found["id"]), "title": str(found["title"])}
    if found.get("matches"):
        raise HttpError(400, "임직원 기록이 여러 건입니다.")
    raise HttpError(400, "임직원 기록이 없습니다.")


def _today_row(user, workspace_id: int, employee_id: int, today: str) -> dict[str, Any] | None:
    result = query_records(
        user,
        {
            "workspace_id": workspace_id,
            "database_slug": "attendance",
            "filters": [
                {"property": "employee", "op": "eq", "value": employee_id},
                {"property": "work_date", "op": "eq", "value": today},
            ],
            "page": 1,
            "page_size": 1,
        },
    )
    rows = list(result.get("data") or [])
    if not rows:
        return None
    return rows[0]


def _moment() -> datetime:
    current = timezone.now()
    if timezone.is_aware(current):
        current = timezone.make_naive(current)
    return current.replace(microsecond=0)


def _clock_text(raw: Any) -> str | None:
    if isinstance(raw, dict):
        raw = raw.get("start")
    if raw is None:
        return None
    text = str(raw).strip().replace(" ", "T")
    if not text:
        return None
    if text.endswith("Z"):
        text = text[:-1]
    plus = text.find("+")
    if plus > 0:
        text = text[:plus]
    dot = text.find(".")
    if dot > 0:
        text = text[:dot]
    return text


def _date_text(raw: Any) -> str | None:
    text = _clock_text(raw)
    if text is None:
        return None
    return text[:10]


def _own_trip(workspace_id: int, employee: dict[str, Any], today: str) -> dict[str, Any] | None:
    return today_trip(trip_database(workspace_id), int(employee["id"]), today)


def _status(
    employee: dict[str, Any],
    record: dict[str, Any] | None,
    today: str,
    trip: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """근태 응답입니다. trip은 본인 오늘 출장이며, 야근 결정처럼 다른 사람 기록을 돌려줄 때는 None입니다."""
    values = record.get("values") if record else {}
    if not isinstance(values, dict):
        values = {}
    check_in = _clock_text(values.get("check_in"))
    check_out = _clock_text(values.get("check_out"))
    if check_out:
        state = "out"
    elif check_in:
        state = "in"
    else:
        state = "none"
    return {
        "state": state,
        "record_id": None if record is None else int(record["id"]),
        "title": "" if record is None else str(record.get("title") or ""),
        "work_date": _date_text(values.get("work_date")) or today,
        "check_in": check_in,
        "check_out": check_out,
        "overtime_minutes": _minutes_value(values.get("overtime_minutes")),
        "overtime_reason": _reason_text(values.get("overtime_reason")),
        "overtime_status": _status_text(values.get("overtime_status")),
        "overtime_reject_reason": _reason_text(values.get(OVERTIME_REJECT_REASON_SLUG)),
        "employee_id": int(employee["id"]),
        "employee_title": str(employee["title"]),
        "trip": trip,
    }


def _minutes_value(raw: Any) -> int | None:
    if raw is None or raw == "":
        return None
    try:
        number = Decimal(str(raw))
    except (InvalidOperation, ValueError):
        return None
    if number != number.to_integral_value():
        return None
    minutes = int(number)
    if minutes < 1:
        return None
    return minutes


def _reason_text(raw: Any) -> str | None:
    if raw is None:
        return None
    text = str(raw).strip()
    return text or None


def _status_text(raw: Any) -> str | None:
    if raw is None:
        return None
    text = str(raw).strip()
    if text not in {"대기", "승인", "반려"}:
        return None
    return text
