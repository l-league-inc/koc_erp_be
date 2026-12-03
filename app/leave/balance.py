"""임직원 한 명의 연차 잔여를 계산합니다.

총연차 = 법정 연차(입사일·기준으로 계산) + 대표가 더 준 휴가(같은 기간)
사용 = 승인된 연차·반차(오전·오후) 일수, 대기 = 대기 중인 연차·반차 일수
잔여 = 총연차 − 사용, 신청 가능 = 잔여 − 대기
휴가는 시작일이 속한 기간에 들어갑니다.
"""

from dataclasses import asdict, dataclass
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from typing import Any

from django.db.models import Sum
from ninja.errors import HttpError

from leave import accrual
from leave.models import LeaveGrant, LeavePolicy
from workspace.models import Database, Property, PropertyValue, Record, RelationLink

LEAVE_SLUG = "leave"
EMPLOYEES_SLUG = "employees"
HIRED_ON_SLUG = "hired_on"

WAITING = "대기"
APPROVED = "승인"
REJECTED = "반려"
STATUS_NAMES = (WAITING, APPROVED, REJECTED)

ANNUAL = "연차"
AM_HALF = "오전반차"
PM_HALF = "오후반차"
# 오전/오후 구분 전에 쓰던 유형입니다. 예전 행과 표 입력을 위해 계속 0.5일로 셉니다.
HALF = "반차"
HALF_TYPES = frozenset({AM_HALF, PM_HALF, HALF})
DEDUCTIBLE: dict[str, Decimal] = {
    ANNUAL: Decimal("1"),
    AM_HALF: Decimal("0.5"),
    PM_HALF: Decimal("0.5"),
    HALF: Decimal("0.5"),
}


@dataclass(frozen=True)
class LeaveRow:
    record_id: int
    leave_type: str
    status: str
    days: Decimal
    start_date: date | None


@dataclass(frozen=True)
class LeaveBalance:
    employee_id: int
    employee_title: str
    basis: str
    as_of: date
    period_start: date
    period_end: date
    hired_on: date | None
    hired_on_missing: bool
    statutory_days: Decimal
    granted_days: Decimal
    total_days: Decimal
    used_days: Decimal
    pending_days: Decimal
    remaining_days: Decimal
    available_days: Decimal

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


def policy_basis(workspace_id: int) -> str:
    basis = (
        LeavePolicy.objects.filter(workspace_id=workspace_id)
        .values_list("basis", flat=True)
        .first()
    )
    return basis or accrual.HIRE_DATE


def employees_database(workspace_id: int) -> Database:
    database = Database.objects.filter(workspace_id=workspace_id, slug=EMPLOYEES_SLUG).first()
    if database is None:
        raise HttpError(400, "임직원 데이터베이스가 없습니다.")
    return database


def employee_record(workspace_id: int, employee_id: int) -> Record:
    record = Record.objects.filter(
        id=employee_id,
        database__workspace_id=workspace_id,
        database__slug=EMPLOYEES_SLUG,
    ).first()
    if record is None:
        raise HttpError(404, "임직원 기록을 찾을 수 없습니다.")
    return record


def hired_on(employee: Record) -> date | None:
    stored = (
        PropertyValue.objects.filter(record=employee, property__slug=HIRED_ON_SLUG)
        .values_list("date_start", flat=True)
        .first()
    )
    return as_date(stored)


def granted_days(workspace_id: int, employee_id: int, start: date, end: date) -> Decimal:
    total = LeaveGrant.objects.filter(
        workspace_id=workspace_id,
        employee_id=employee_id,
        granted_on__gte=start,
        granted_on__lte=end,
    ).aggregate(total=Sum("days"))["total"]
    return Decimal(total or 0)


def leave_rows(leave_db: Database, employee_id: int) -> list[LeaveRow]:
    """leave 데이터베이스에서 이 임직원에게 걸린 휴가 행입니다."""
    record_ids = list(
        RelationLink.objects.filter(
            property__database=leave_db,
            property__slug="employee",
            to_record_id=employee_id,
            from_record__deleted_at__isnull=True,
        ).values_list("from_record_id", flat=True)
    )
    if not record_ids:
        return []
    cells: dict[int, dict[str, Any]] = {record_id: {} for record_id in record_ids}
    stored = PropertyValue.objects.filter(
        record_id__in=record_ids,
        property__database=leave_db,
        property__slug__in=("leave_type", "approval_status", "days", "start_date", "end_date"),
    ).values_list("record_id", "property__slug", "text_value", "number_value", "date_start")
    for record_id, slug, text, number, start in stored:
        cell = cells[record_id]
        if slug == "days":
            cell["days"] = number
        elif slug in {"start_date", "end_date"}:
            cell[slug] = as_date(start)
        else:
            cell[slug] = str(text or "").strip()
    rows: list[LeaveRow] = []
    for record_id, cell in cells.items():
        leave_type = cell.get("leave_type") or ""
        start = cell.get("start_date")
        days = cell.get("days")
        if days is None:
            days = default_days(leave_type, start, cell.get("end_date"))
        rows.append(
            LeaveRow(
                record_id=record_id,
                leave_type=leave_type,
                status=cell.get("approval_status") or "",
                days=Decimal(days),
                start_date=start,
            )
        )
    return rows


def employee_balance(
    workspace_id: int,
    employee: Record,
    as_of: date,
    *,
    exclude_record_id: int | None = None,
) -> LeaveBalance:
    basis = policy_basis(workspace_id)
    joined = hired_on(employee)
    start, end = accrual.leave_period(joined, basis, as_of)
    statutory = accrual.statutory_days(joined, basis, as_of)
    granted = granted_days(workspace_id, employee.id, start, end)
    used = Decimal(0)
    pending = Decimal(0)
    leave_db = Database.objects.filter(workspace_id=workspace_id, slug=LEAVE_SLUG).first()
    rows = leave_rows(leave_db, employee.id) if leave_db is not None else []
    for row in rows:
        if row.record_id == exclude_record_id or row.leave_type not in DEDUCTIBLE:
            continue
        if row.start_date is None or not start <= row.start_date <= end:
            continue
        if row.status == APPROVED:
            used += row.days
        elif row.status == WAITING:
            pending += row.days
    total = statutory + granted
    remaining = total - used
    return LeaveBalance(
        employee_id=employee.id,
        employee_title=employee.title,
        basis=basis,
        as_of=as_of,
        period_start=start,
        period_end=end,
        hired_on=joined,
        hired_on_missing=joined is None,
        statutory_days=statutory,
        granted_days=granted,
        total_days=total,
        used_days=used,
        pending_days=pending,
        remaining_days=remaining,
        available_days=remaining - pending,
    )


def count_days(leave_type: str, start: date, end: date | None) -> Decimal:
    """연차는 평일 수, 오전반차·오후반차(예전 반차 포함)는 0.5일입니다. 다른 유형도 평일 수로 셉니다."""
    end = end or start
    if end < start:
        raise HttpError(400, "휴가 종료일은 시작일보다 빠를 수 없습니다.")
    if leave_type in HALF_TYPES:
        if end != start:
            raise HttpError(400, "반차는 하루만 신청할 수 있습니다.")
        return DEDUCTIBLE[leave_type]
    weekdays = accrual.weekdays_between(start, end)
    if weekdays == 0:
        raise HttpError(400, "휴가 기간에 평일이 없습니다.")
    return Decimal(weekdays)


def shortage_message(available: Decimal, days: Decimal) -> str:
    """신청 일수가 신청 가능 일수를 넘으면 409 문구를, 아니면 빈 문자열을 돌려줍니다."""
    if days <= available:
        return ""
    return (
        f"남은 연차가 부족합니다. 신청 가능 {format_days(available)}일, "
        f"신청 {format_days(days)}일입니다."
    )


def default_days(leave_type: str, start: date | None, end: date | None) -> Decimal:
    """저장된 사용일수가 없을 때 쓰는 값입니다. 날짜가 없으면 유형 기본값입니다."""
    if start is None:
        return DEDUCTIBLE.get(leave_type, Decimal(0))
    try:
        return count_days(leave_type, start, end)
    except HttpError:
        return DEDUCTIBLE.get(leave_type, Decimal(0))


def as_date(raw: Any) -> date | None:
    if raw is None or raw == "":
        return None
    if isinstance(raw, datetime):
        return raw.date()
    if isinstance(raw, date):
        return raw
    if isinstance(raw, dict):
        return as_date(raw.get("start"))
    text = str(raw).strip()[:10]
    try:
        return date.fromisoformat(text)
    except ValueError:
        return None


def as_decimal(raw: Any) -> Decimal | None:
    if raw is None or raw == "" or isinstance(raw, bool):
        return None
    try:
        return Decimal(str(raw))
    except (InvalidOperation, ValueError):
        return None


def format_days(days: Decimal) -> str:
    return format(Decimal(days).normalize(), "f")


def is_resigned(employees: Database, employee_id: int) -> bool:
    from employee.employment import resigned_record_ids

    return employee_id in resigned_record_ids(employees, [employee_id])


def ensure_property(database: Database, slug: str, name: str, prop_type: str, config: dict) -> Property:
    prop = database.properties.filter(slug=slug).first()
    if prop is not None:
        return prop
    position = database.properties.order_by("-position").values_list("position", flat=True).first() or 0
    return Property.objects.create(
        database=database,
        name=name,
        slug=slug,
        type=prop_type,
        config=config,
        position=position + 1,
    )
