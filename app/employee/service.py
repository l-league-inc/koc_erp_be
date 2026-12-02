from datetime import date
from typing import Any

from django.db import transaction
from django.utils import timezone
from ninja.errors import HttpError

from employee.employment import (
    LEFT_ON_SLUG,
    RESIGNED,
    STATUS_SLUG,
    ensure_status_options,
    is_employees,
    linked_user,
    stored_status,
)
from workspace.models import Record, RecordActivity
from workspace.utils import export_values, get_record, update_record


def employment(user, workspace_id: int, record_id: int) -> dict[str, Any]:
    record = _employee_record(user, workspace_id, record_id)
    return _serialize(record)


def resign(user, workspace_id: int, record_id: int, left_on: date | None) -> dict[str, Any]:
    with transaction.atomic():
        record = _employee_record(user, workspace_id, record_id)
        if stored_status(record) == RESIGNED:
            raise HttpError(409, "이미 퇴사 처리된 임직원입니다.")
        values: dict[str, Any] = {STATUS_SLUG: RESIGNED}
        if record.database.properties.filter(slug=LEFT_ON_SLUG).exists():
            values[LEFT_ON_SLUG] = (left_on or timezone.now().date()).isoformat()
        update_record(user, record.id, {"values": values}, RecordActivity.Source.USER)
    return _serialize(record)


def reinstate(user, workspace_id: int, record_id: int, status: str) -> dict[str, Any]:
    with transaction.atomic():
        record = _employee_record(user, workspace_id, record_id)
        if stored_status(record) != RESIGNED:
            raise HttpError(409, "퇴사 상태인 임직원만 복직할 수 있습니다.")
        update_record(
            user, record.id, {"values": {STATUS_SLUG: status}}, RecordActivity.Source.USER
        )
    return _serialize(record)


def _employee_record(user, workspace_id: int, record_id: int) -> Record:
    record = get_record(user, record_id)
    if record.database.workspace_id != workspace_id or not is_employees(record.database):
        raise HttpError(404, "임직원 레코드를 찾을 수 없습니다.")
    if ensure_status_options(record.database) is None:
        raise HttpError(400, "임직원 데이터베이스에 재직상태 속성이 없습니다.")
    return record


def _serialize(record: Record) -> dict[str, Any]:
    record.refresh_from_db()
    values = export_values(record)
    left_on = values.get(LEFT_ON_SLUG)
    if isinstance(left_on, dict):
        left_on = left_on.get("start")
    account = linked_user(record)
    return {
        "record_id": record.id,
        "title": record.title,
        "employment_status": values.get(STATUS_SLUG) or None,
        "left_on": str(left_on)[:10] if left_on else None,
        "account": (
            {"user_id": account.id, "email": account.email, "is_active": account.is_active}
            if account is not None
            else None
        ),
    }
