"""임직원 재직상태(재직·휴직·퇴사)와 로그인 계정을 맞춥니다.

표에서 재직상태를 바꾸든 전용 API를 부르든 같은 레코드 저장 경로를 탑니다.
저장 전에 `check_employment_write`로 권한을 보고, 저장 후 `apply_employment_change`로 계정을 맞춥니다.

- 퇴사로 바뀌면: 사내 이메일과 같은 계정의 로그인을 막고(`is_active=False`, 정지 상태),
  발급된 토큰을 지웁니다. 퇴사일이 비어 있으면 오늘로 채웁니다.
- 퇴사에서 재직·휴직으로 돌아오면: 계정을 다시 활성으로 돌리고 퇴사일을 비웁니다.
- 재직과 휴직 사이 이동은 계정에 영향이 없습니다.
"""

from dataclasses import dataclass
from typing import Any, Iterable

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.db import transaction
from django.utils import timezone
from ninja.errors import HttpError

from workspace.models import Database, Property, PropertyValue, Record, WorkspaceMember

EMPLOYEES_SLUG = "employees"
STATUS_SLUG = "employment_status"
LEFT_ON_SLUG = "left_on"
EMAIL_SLUG = "email"

ACTIVE = "재직"
LEAVE = "휴직"
RESIGNED = "퇴사"

STATUS_OPTIONS: tuple[dict[str, str], ...] = (
    {"id": "employed", "name": ACTIVE, "color": "green"},
    {"id": "on_leave", "name": LEAVE, "color": "yellow"},
    {"id": "resigned", "name": RESIGNED, "color": "gray"},
)

_MANAGER_ROLES = {WorkspaceMember.Role.OWNER, WorkspaceMember.Role.ADMIN}


@dataclass(frozen=True)
class EmployeeLink:
    """워크스페이스 멤버 계정과 이메일로 연결된 임직원 행입니다."""

    record_id: int
    status: str | None

    @property
    def is_employed(self) -> bool:
        """퇴사가 아니면 재직 중으로 봅니다. 재직상태가 비어 있어도 마찬가지입니다."""
        return self.status != RESIGNED


@dataclass(frozen=True)
class EmploymentChange:
    record: Record
    before: str | None
    after: str | None


def is_employees(database: Database) -> bool:
    return database.slug == EMPLOYEES_SLUG


def ensure_status_options(database: Database) -> Property | None:
    """재직상태 속성에 재직·휴직·퇴사 선택지가 없으면 붙입니다."""
    prop = database.properties.filter(slug=STATUS_SLUG).first()
    if prop is None:
        return None
    options = list((prop.config or {}).get("options") or [])
    names = {str(item.get("name")) for item in options if isinstance(item, dict)}
    ids = {str(item.get("id")) for item in options if isinstance(item, dict)}
    changed = False
    for option in STATUS_OPTIONS:
        if option["name"] in names:
            continue
        added = dict(option)
        if added["id"] in ids:
            added["id"] = f"{added['id']}_{len(options)}"
        options.append(added)
        changed = True
    if changed:
        prop.config = {**(prop.config or {}), "options": options}
        prop.save(update_fields=["config", "updated_at"])
    return prop


def stored_status(record: Record | None) -> str | None:
    if record is None or record.pk is None:
        return None
    stored = (
        PropertyValue.objects.filter(record=record, property__slug=STATUS_SLUG)
        .values_list("text_value", flat=True)
        .first()
    )
    return stored or None


def resigned_record_ids(database: Database, record_ids: list[int]) -> set[int]:
    """주어진 임직원 레코드 중 퇴사 상태인 id입니다."""
    if not record_ids:
        return set()
    return set(
        PropertyValue.objects.filter(
            record_id__in=record_ids,
            property__database=database,
            property__slug=STATUS_SLUG,
            text_value=RESIGNED,
        ).values_list("record_id", flat=True)
    )


def check_employment_write(
    user,
    database: Database,
    values: dict[str, Any] | None,
    record: Record | None,
) -> EmploymentChange | None:
    """재직상태가 퇴사로 들어가거나 퇴사에서 나오는 저장이면 권한을 확인합니다."""
    if not values or not is_employees(database) or STATUS_SLUG not in values:
        return None
    prop = ensure_status_options(database)
    if prop is None:
        return None
    after = _incoming_status(prop, values[STATUS_SLUG])
    before = stored_status(record)
    if after == before or (after is None and before != RESIGNED):
        return None
    if RESIGNED not in {before, after}:
        return None
    _require_manager(user, database.workspace_id)
    if after == RESIGNED and record is not None:
        _reject_protected_target(user, database.workspace_id, record, values)
    return EmploymentChange(record=record, before=before, after=after) if record else None


def apply_employment_change(change: EmploymentChange | None) -> None:
    """저장된 재직상태에 맞춰 퇴사일과 로그인 계정을 맞춥니다."""
    if change is None:
        return
    from workspace.utils import apply_values

    record = change.record
    has_left_on = record.database.properties.filter(slug=LEFT_ON_SLUG).exists()
    if change.after == RESIGNED:
        if has_left_on and not _has_left_on(record):
            apply_values(record, {LEFT_ON_SLUG: timezone.now().date().isoformat()})
        _deactivate_account(record)
        return
    if change.before == RESIGNED:
        if has_left_on:
            apply_values(record, {LEFT_ON_SLUG: None})
        _reactivate_account(record)


def employee_links(workspace_id: int, emails: Iterable[str]) -> dict[str, EmployeeLink]:
    """계정 이메일(소문자)마다 연결된 임직원 행과 재직상태입니다.

    임직원 명부의 사내 이메일과 대소문자 없이 같은 행을 찾습니다. 같은 이메일 행이 여럿이면
    어느 쪽인지 알 수 없으므로 결과에서 뺍니다. 명부가 없거나 맞는 행이 없으면 빈 dict입니다.
    """
    wanted = {str(email or "").strip().lower() for email in emails}
    wanted.discard("")
    if not wanted:
        return {}
    database = Database.objects.filter(workspace_id=workspace_id, slug=EMPLOYEES_SLUG).first()
    if database is None:
        return {}
    matches: dict[str, list[int]] = {}
    rows = PropertyValue.objects.filter(
        property__database=database,
        property__slug=EMAIL_SLUG,
        record__deleted_at__isnull=True,
    ).values_list("record_id", "text_value")
    for record_id, text in rows:
        email = str(text or "").strip().lower()
        if email in wanted:
            matches.setdefault(email, []).append(record_id)
    single = {email: ids[0] for email, ids in matches.items() if len(ids) == 1}
    statuses = dict(
        PropertyValue.objects.filter(
            record_id__in=single.values(),
            property__slug=STATUS_SLUG,
        ).values_list("record_id", "text_value")
    )
    return {
        email: EmployeeLink(record_id=record_id, status=statuses.get(record_id) or None)
        for email, record_id in single.items()
    }


def linked_user(record: Record):
    """임직원 사내 이메일과 같은 계정입니다. 이메일이 없거나 계정이 없으면 None입니다."""
    email = _record_email(record)
    if not email:
        return None
    User = get_user_model()
    return (
        User.objects.filter(email__iexact=email)
        .exclude(status=User.UserStatusChoice.WITHDRAW)
        .first()
    )


def _incoming_status(prop: Property, raw: Any) -> str | None:
    from workspace.utils import match_option_name

    if raw is None or raw == "" or raw == []:
        return None
    return match_option_name(prop, raw)


def _require_manager(user, workspace_id: int) -> None:
    User = get_user_model()
    if getattr(user, "permission_type", None) == User.UserPermissionTypeChoices.ADMIN:
        return
    role = (
        WorkspaceMember.objects.filter(workspace_id=workspace_id, user=user)
        .values_list("role", flat=True)
        .first()
    )
    if role not in _MANAGER_ROLES:
        raise HttpError(403, "퇴사 처리와 복직은 관리자만 할 수 있습니다.")


def _reject_protected_target(
    user, workspace_id: int, record: Record, values: dict[str, Any]
) -> None:
    email = str(values.get(EMAIL_SLUG) or "").strip() or _record_email(record)
    if not email:
        return
    if email.lower() == str(getattr(user, "email", "") or "").strip().lower():
        raise HttpError(400, "본인은 퇴사 처리할 수 없습니다.")
    is_owner = WorkspaceMember.objects.filter(
        workspace_id=workspace_id,
        user__email__iexact=email,
        role=WorkspaceMember.Role.OWNER,
    ).exists()
    if is_owner:
        raise HttpError(400, "워크스페이스 소유자는 퇴사 처리할 수 없습니다. 먼저 역할을 바꾸세요.")


def _record_email(record: Record) -> str:
    stored = (
        PropertyValue.objects.filter(record=record, property__slug=EMAIL_SLUG)
        .values_list("text_value", flat=True)
        .first()
    )
    return str(stored or "").strip()


def _has_left_on(record: Record) -> bool:
    return PropertyValue.objects.filter(
        record=record, property__slug=LEFT_ON_SLUG, date_start__isnull=False
    ).exists()


def _deactivate_account(record: Record) -> None:
    from user.models import Jwt

    account = linked_user(record)
    if account is None:
        return
    User = get_user_model()
    account.is_active = False
    account.is_employee = False
    account.status = User.UserStatusChoice.SUSPENDED
    account.save(update_fields=["is_active", "is_employee", "status"])
    Jwt.objects.filter(user=account).delete()
    _drop_auth_cache(account.id)


def _reactivate_account(record: Record) -> None:
    account = linked_user(record)
    if account is None or account.is_active:
        return
    User = get_user_model()
    account.is_active = True
    account.is_employee = True
    if account.status == User.UserStatusChoice.SUSPENDED:
        account.status = User.UserStatusChoice.ACTIVE
    account.save(update_fields=["is_active", "is_employee", "status"])
    _drop_auth_cache(account.id)


def _drop_auth_cache(user_id: int) -> None:
    key = f"auth_user_{user_id}"
    cache.delete(key)
    transaction.on_commit(lambda: cache.delete(key))
