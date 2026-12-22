"""오늘 출장 찾기입니다. 근태 오늘 상태와 출장 복귀 처리가 함께 씁니다.

오늘이 출장기간(시작일~종료일, 종료일이 없으면 시작일 하루)에 드는 본인 출장 중
반려·취소되지 않은 건(대기·승인)을 고릅니다. 여러 건이면 복귀 전인 건, 늦게 시작한 건을 먼저 씁니다.
"""

from typing import Any

from approval.guard import CANCELLED, RETURNED_AT_SLUG, TRIP_SLUG, requester_slug
from attendance.guard import _norm_clock, _norm_date
from leave.balance import REJECTED
from leave.guard import _safe_ids
from workspace.models import Database, PropertyValue, Record
from workspace.utils import export_values


def trip_database(workspace_id: int) -> Database | None:
    return Database.objects.filter(workspace_id=workspace_id, slug=TRIP_SLUG).first()


def today_trip(database: Database | None, employee_id: int, today: str) -> dict[str, Any] | None:
    """오늘 진행 중인 본인 출장 한 건의 요약입니다. 없으면 None입니다."""
    if database is None:
        return None
    mine = [
        record_id
        for record_id, raw in PropertyValue.objects.filter(
            property__database=database,
            property__slug=requester_slug(TRIP_SLUG),
            record__deleted_at__isnull=True,
        ).values_list("record_id", "json_value")
        if employee_id in _safe_ids(raw)
    ]
    found: list[dict[str, Any]] = []
    for record in Record.objects.filter(id__in=mine):
        trip = trip_summary(record)
        if trip is None or trip["approval_status"] in {REJECTED, CANCELLED}:
            continue
        if trip["start_date"] <= today <= trip["end_date"]:
            found.append(trip)
    if not found:
        return None
    found.sort(key=lambda trip: (trip["start_date"], trip["record_id"]), reverse=True)
    found.sort(key=lambda trip: trip["returned_at"] is not None)
    return found[0]


def trip_summary(record: Record) -> dict[str, Any] | None:
    """출장 행을 근태 응답의 trip 모양으로 바꿉니다. 출장기간이 없으면 None입니다."""
    values = export_values(record)
    start, end = _period(values.get("period"))
    if start is None:
        return None
    status = str(values.get("approval_status") or "").strip()
    destination = str(values.get("destination") or "").strip()
    return {
        "record_id": int(record.id),
        "title": str(record.title or ""),
        "destination": destination or None,
        "start_date": start,
        "end_date": end or start,
        "approval_status": status or None,
        "returned_at": _norm_clock(values.get(RETURNED_AT_SLUG)),
    }


def _period(raw: Any) -> tuple[str | None, str | None]:
    if isinstance(raw, dict):
        return _norm_date(raw.get("start")), _norm_date(raw.get("end"))
    return _norm_date(raw), None
