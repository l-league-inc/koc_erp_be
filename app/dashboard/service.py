"""홈 대시보드에 보여 줄 숫자와 목록을 모읍니다.

근무 기록, 휴가, 신청서는 워크스페이스 데이터베이스 레코드라 PropertyValue·RelationLink를
직접 셉니다. 데이터베이스가 아직 없으면 오류 대신 0을 돌려줍니다.

관리자·소유자는 전부 보고, 멤버는 본인이 처리할 수 있는 항목만 셉니다.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal
from typing import Any

from django.db.models import Count, F, Max, Q
from django.utils import timezone
from ninja.errors import HttpError

from approval.guard import CANCEL_STATUS_SLUG, EXPENSE_SLUG, PURCHASE_SLUG, TRIP_SLUG
from assistant.models import WorkbotRun
from employee.employment import resigned_record_ids
from leave.balance import APPROVED, LEAVE_SLUG, WAITING, as_date
from mail.digest import member_accounts, team_digest
from mail.models import MailMessage
from workspace.models import (
    Database,
    PropertyValue,
    Record,
    RecordActivity,
    RelationLink,
    WorkspaceMember,
)
from workspace.page_access import hidden_for
from workspace.utils import get_membership, serialize_activity

MANAGER_ROLES = {WorkspaceMember.Role.OWNER, WorkspaceMember.Role.ADMIN}
ACTIVITY_DEFAULT = 20
ACTIVITY_MAX = 50
LOW_REMAINING_DAYS = Decimal(3)
URGENT_DAYS = 7
URGENT_LIMIT = 20
AFTER_SERVICE_SLUG = "after_service"
AFTER_SERVICE_CLOSED = ("종결", "완료")

PENDING_ITEMS: tuple[tuple[str, str, str], ...] = (
    ("forms", "양식 제출 확인", "휴가, 지출 신청서, 출장 신청, 출장 취소 요청이 확인을 기다립니다."),
    ("workbot_runs", "워크봇 실행 확정", "확정해야 반영되는 실행 결과입니다."),
    ("after_service", "미처리 A/S 접수", "담당자가 정해지지 않은 접수입니다."),
    ("purchase_requests", "구매 요청 승인", "승인 후 발주를 진행할 수 있습니다."),
)


@dataclass(frozen=True)
class Viewer:
    user: Any
    workspace_id: int
    is_manager: bool


def viewer(user, workspace_id: int) -> Viewer:
    membership = get_membership(user, workspace_id)
    return Viewer(user, workspace_id, membership.role in MANAGER_ROLES)


# ── 요약: 출근·휴가 인원, 확인이 필요한 항목 ─────────────────────────────


def summary(user, workspace_id: int) -> dict[str, Any]:
    who = viewer(user, workspace_id)
    today = _today()
    active = _active_employees(workspace_id)
    clocked_in, working = _attendance_today(workspace_id, today, active)
    on_leave = _on_leave(workspace_id, today, active)
    return {
        "date": today,
        "is_manager": who.is_manager,
        "attendance": {
            "employee_count": len(active),
            "clocked_in_count": len(clocked_in),
            "working_count": len(working),
            "on_leave_count": len(on_leave),
            "on_leave": on_leave,
        },
        "pending": pending(who),
    }


def pending(who: Viewer) -> dict[str, Any]:
    leave_waiting = _count_status(who.workspace_id, LEAVE_SLUG, WAITING) if who.is_manager else 0
    expense_waiting = _count_status(who.workspace_id, EXPENSE_SLUG, WAITING) if who.is_manager else 0
    trip_waiting = _count_status(who.workspace_id, TRIP_SLUG, WAITING) if who.is_manager else 0
    cancel_waiting = (
        _count_status(who.workspace_id, TRIP_SLUG, WAITING, CANCEL_STATUS_SLUG) if who.is_manager else 0
    )
    counts: dict[str, int] = {
        "forms": leave_waiting + expense_waiting + trip_waiting + cancel_waiting,
        "workbot_runs": _waiting_runs(who),
        "after_service": _unassigned_after_service(who.workspace_id),
        "purchase_requests": (
            _count_status(who.workspace_id, PURCHASE_SLUG, WAITING) if who.is_manager else 0
        ),
    }
    items: list[dict[str, Any]] = []
    for key, label, description in PENDING_ITEMS:
        item: dict[str, Any] = {
            "key": key,
            "label": label,
            "description": description,
            "count": counts[key],
            "breakdown": None,
        }
        if key == "forms":
            item["breakdown"] = {
                "leave": leave_waiting,
                "expense": expense_waiting,
                "trip": trip_waiting,
                "trip_cancel": cancel_waiting,
            }
        items.append(item)
    return {"total": sum(counts.values()), "items": items}


def _today() -> date:
    current = timezone.now()
    if timezone.is_aware(current):
        current = timezone.make_naive(current)
    return current.date()


def _database(workspace_id: int, slug: str) -> Database | None:
    return Database.objects.filter(workspace_id=workspace_id, slug=slug).first()


def _active_employees(workspace_id: int) -> dict[int, str]:
    """퇴사자를 뺀 임직원 레코드 id와 이름입니다. 휴직자는 포함합니다."""
    employees = _database(workspace_id, "employees")
    if employees is None:
        return {}
    rows = dict(Record.objects.filter(database=employees).values_list("id", "title"))
    resigned = resigned_record_ids(employees, list(rows))
    return {record_id: title for record_id, title in rows.items() if record_id not in resigned}


def _employee_links(database: Database, record_ids: list[int], slug: str = "employee") -> dict[int, list[int]]:
    links: dict[int, list[int]] = {}
    rows = RelationLink.objects.filter(
        property__database=database,
        property__slug=slug,
        from_record_id__in=record_ids,
        to_record__deleted_at__isnull=True,
    ).values_list("from_record_id", "to_record_id")
    for from_id, to_id in rows:
        links.setdefault(from_id, []).append(to_id)
    return links


def _filled(database: Database, record_ids: list[int], slug: str) -> set[int]:
    return set(
        PropertyValue.objects.filter(
            property__database=database,
            property__slug=slug,
            record_id__in=record_ids,
            date_start__isnull=False,
        ).values_list("record_id", flat=True)
    )


def _attendance_today(
    workspace_id: int,
    today: date,
    active: dict[int, str],
) -> tuple[set[int], set[int]]:
    """오늘 출근한 임직원 id와, 그중 아직 퇴근하지 않은 임직원 id입니다."""
    attendance = _database(workspace_id, "attendance")
    if attendance is None:
        return set(), set()
    record_ids = list(
        PropertyValue.objects.filter(
            property__database=attendance,
            property__slug="work_date",
            date_start__date=today,
            record__deleted_at__isnull=True,
        ).values_list("record_id", flat=True)
    )
    if not record_ids:
        return set(), set()
    links = _employee_links(attendance, record_ids)
    checked_in = _filled(attendance, record_ids, "check_in")
    checked_out = _filled(attendance, record_ids, "check_out")
    clocked_in: set[int] = set()
    working: set[int] = set()
    for record_id in checked_in:
        for employee_id in links.get(record_id, []):
            if employee_id not in active:
                continue
            clocked_in.add(employee_id)
            if record_id not in checked_out:
                working.add(employee_id)
    return clocked_in, working


def _on_leave(workspace_id: int, today: date, active: dict[int, str]) -> list[dict[str, Any]]:
    """오늘이 승인된 휴가 기간(시작일~종료일, 종료일이 없으면 시작일)에 드는 임직원입니다."""
    leave_db = _database(workspace_id, LEAVE_SLUG)
    if leave_db is None:
        return []
    approved = PropertyValue.objects.filter(
        property__database=leave_db,
        property__slug="approval_status",
        text_value=APPROVED,
        record__deleted_at__isnull=True,
    ).values("record_id")
    cells: dict[int, dict[str, Any]] = {}
    rows = PropertyValue.objects.filter(
        property__database=leave_db,
        property__slug__in=("start_date", "end_date", "leave_type"),
        record_id__in=approved,
    ).values_list("record_id", "property__slug", "text_value", "date_start")
    for record_id, slug, text, start in rows:
        cell = cells.setdefault(record_id, {})
        cell[slug] = str(text or "").strip() if slug == "leave_type" else as_date(start)
    covering: list[int] = []
    for record_id, cell in cells.items():
        start = cell.get("start_date")
        end = cell.get("end_date") or start
        if start is not None and end is not None and start <= today <= end:
            covering.append(record_id)
    links = _employee_links(leave_db, covering)
    seen: set[int] = set()
    result: list[dict[str, Any]] = []
    for record_id in sorted(covering):
        cell = cells[record_id]
        for employee_id in links.get(record_id, []):
            if employee_id not in active or employee_id in seen:
                continue
            seen.add(employee_id)
            start = cell.get("start_date")
            result.append(
                {
                    "employee_id": employee_id,
                    "employee_title": active[employee_id],
                    "record_id": record_id,
                    "leave_type": cell.get("leave_type") or "",
                    "start_date": start,
                    "end_date": cell.get("end_date") or start,
                }
            )
    result.sort(key=lambda item: (item["employee_title"], item["employee_id"]))
    return result


def _count_status(workspace_id: int, slug: str, status: str, status_slug: str = "approval_status") -> int:
    return PropertyValue.objects.filter(
        property__database__workspace_id=workspace_id,
        property__database__slug=slug,
        property__database__deleted_at__isnull=True,
        property__slug=status_slug,
        text_value=status,
        record__deleted_at__isnull=True,
    ).count()


def _waiting_runs(who: Viewer) -> int:
    runs = WorkbotRun.objects.filter(
        status=WorkbotRun.Status.WAITING,
        workbot__workspace_id=who.workspace_id,
        workbot__deleted_at__isnull=True,
    )
    if not who.is_manager:
        runs = runs.filter(workbot__owner=who.user)
    return runs.count()


def _unassigned_after_service(workspace_id: int) -> int:
    """처리담당이 비어 있고 종결·완료되지 않은 A/S 접수 수입니다."""
    database = _database(workspace_id, AFTER_SERVICE_SLUG)
    if database is None:
        return 0
    assigned = RelationLink.objects.filter(
        property__database=database,
        property__slug="handler",
        to_record__deleted_at__isnull=True,
    ).values("from_record_id")
    closed = PropertyValue.objects.filter(
        property__database=database,
        property__slug="status",
        text_value__in=AFTER_SERVICE_CLOSED,
    ).values("record_id")
    return (
        Record.objects.filter(database=database)
        .exclude(id__in=assigned)
        .exclude(id__in=closed)
        .count()
    )


# ── 최근 활동 ─────────────────────────────────────────────────────────


def activity(user, workspace_id: int, limit: int = ACTIVITY_DEFAULT) -> list[dict[str, Any]]:
    viewer(user, workspace_id)
    hidden = hidden_for(user, workspace_id)
    size = max(1, min(int(limit or ACTIVITY_DEFAULT), ACTIVITY_MAX))
    rows = (
        RecordActivity.objects.filter(
            record__database__workspace_id=workspace_id,
            record__deleted_at__isnull=True,
            record__database__deleted_at__isnull=True,
        )
        .exclude(record__database_id__in=hidden.database_ids)
        .select_related("actor", "record", "record__database")
        .order_by("-id")[:size]
    )
    result: list[dict[str, Any]] = []
    for row in rows:
        item = serialize_activity(row)
        item.pop("changes", None)
        item.update(
            {
                "record_id": row.record_id,
                "record_title": row.record.title,
                "database_id": row.record.database_id,
                "database_slug": row.record.database.slug,
                "database_name": row.record.database.name,
            }
        )
        result.append(item)
    return result


# ── 연차 ──────────────────────────────────────────────────────────────


def leave(user, workspace_id: int) -> dict[str, Any]:
    from leave import service as leave_service

    who = viewer(user, workspace_id)
    if not who.is_manager:
        try:
            mine = leave_service.my_balance(user, workspace_id, None, None)
        except HttpError:
            mine = None
        return {"is_manager": False, "mine": mine, "employees": [], "totals": None, "low_remaining": []}
    try:
        balances = leave_service.all_balances(user, workspace_id, None)
    except HttpError as exc:
        if exc.status_code != 400:
            raise
        balances = []
    try:
        mine = leave_service.my_balance(user, workspace_id, None, None)
    except HttpError:
        mine = None
    keys = ("total_days", "used_days", "pending_days", "remaining_days")
    totals = {key: sum((Decimal(item[key]) for item in balances), Decimal(0)) for key in keys}
    low = [
        item
        for item in balances
        if Decimal(item["total_days"]) > 0 and Decimal(item["remaining_days"]) < LOW_REMAINING_DAYS
    ]
    return {
        "is_manager": True,
        "mine": mine,
        "employees": balances,
        "totals": totals,
        "low_remaining": low,
    }


# ── 메일 ──────────────────────────────────────────────────────────────


def mail(user, workspace_id: int, *, refresh: bool = False) -> dict[str, Any]:
    who = viewer(user, workspace_id)
    if not who.is_manager:
        raise HttpError(403, "전체 멤버 메일은 관리자만 볼 수 있습니다.")
    accounts = list(member_accounts(workspace_id).select_related("user").order_by("user__name", "id"))
    today = _today()
    start_of_day = timezone.now().replace(hour=0, minute=0, second=0, microsecond=0)
    since_urgent = timezone.now() - timedelta(days=URGENT_DAYS)
    stats = {
        row["account_id"]: row
        for row in MailMessage.objects.filter(account__in=accounts)
        .values("account_id")
        .annotate(
            today_count=Count("id", filter=_received_since(start_of_day)),
            urgent_count=Count(
                "id",
                filter=Q(importance=MailMessage.Importance.URGENT) & _received_since(start_of_day),
            ),
            latest_id=Max("id"),
        )
    }
    latest_ids = [row["latest_id"] for row in stats.values() if row["latest_id"]]
    latest = {row.account_id: row for row in MailMessage.objects.filter(id__in=latest_ids)}
    digest = team_digest(user, workspace_id, refresh=refresh)
    members: list[dict[str, Any]] = []
    for account in accounts:
        row = stats.get(account.id, {})
        newest = latest.get(account.id)
        members.append(
            {
                "user_id": account.user_id,
                "name": account.user.name or account.user.email,
                "today_count": int(row.get("today_count") or 0),
                "urgent_count": int(row.get("urgent_count") or 0),
                "latest_subject": newest.subject if newest is not None else "",
                "latest_at": (newest.sent_at or newest.created_at) if newest is not None else None,
                "summary": digest.members.get(account.user_id, ""),
            }
        )
    urgent = (
        MailMessage.objects.filter(account__in=accounts, importance=MailMessage.Importance.URGENT)
        .filter(_received_since(since_urgent))
        .select_related("account__user")
        .order_by(F("sent_at").desc(nulls_last=True), "-id")[:URGENT_LIMIT]
    )
    return {
        "date": today,
        "overall_summary": digest.overall,
        "summary_stale": digest.stale,
        "summary_generated_at": digest.generated_at,
        "members": members,
        "urgent": [
            {
                "id": message.id,
                "user_id": message.account.user_id,
                "user_name": message.account.user.name or message.account.user.email,
                "uid": message.uid,
                "folder": message.folder,
                "subject": message.subject,
                "sender": message.sender,
                "sent_at": message.sent_at,
                "snippet": message.snippet,
            }
            for message in urgent
        ],
    }


def _received_since(moment) -> Q:
    return Q(sent_at__gte=moment) | Q(sent_at__isnull=True, created_at__gte=moment)
