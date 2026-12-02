"""임직원 명부 레코드 저장 규칙입니다.

임직원 행의 이메일과 이름은 로그인 계정과 본인 기록(근태·휴가·결재)을 잇는 열쇠입니다.
그래서 남의 행을 고치거나 자기 행의 신원 값을 바꾸는 일은 관리자 화면에서만 허용합니다.

- 관리자·소유자(또는 시스템 관리자)가 사용자 화면에서 저장: 무엇이든 고칠 수 있습니다.
- 그 밖의 경로(멤버, MCP·에이전트를 거친 관리자): 본인 행의 연락처와 위치만 고칠 수 있고,
  새 임직원 행을 만들거나 지울 수 없습니다.

근태·휴가·출장·지출·구매 기록의 본문도 같은 원칙으로 본인 것만 고칩니다(guard_record_body).
값은 각 모듈 guard가 맡습니다.
"""

from typing import Any

from django.contrib.auth import get_user_model
from ninja.errors import HttpError

from workspace.models import Database, Record, RecordActivity, WorkspaceMember

EMPLOYEES_SLUG = "employees"
SELF_EDITABLE_SLUGS: frozenset[str] = frozenset({"phone", "location"})
_MANAGER_ROLES = {WorkspaceMember.Role.OWNER, WorkspaceMember.Role.ADMIN}


def is_employee_admin(user, workspace_id: int) -> bool:
    """워크스페이스 소유자·관리자이거나 시스템 관리자입니다."""
    User = get_user_model()
    if getattr(user, "permission_type", None) == User.UserPermissionTypeChoices.ADMIN:
        return True
    role = (
        WorkspaceMember.objects.filter(workspace_id=workspace_id, user=user)
        .values_list("role", flat=True)
        .first()
    )
    return role in _MANAGER_ROLES


def guard_employee_write(
    user,
    database: Database,
    values: dict[str, Any] | None,
    record: Record | None = None,
    *,
    source: str = "",
    creating: bool = False,
) -> None:
    """임직원 행 저장 전에 남의 행이나 신원 값을 바꾸려는지 확인합니다."""
    if database.slug != EMPLOYEES_SLUG or values is None:
        return
    if source == RecordActivity.Source.USER and is_employee_admin(user, database.workspace_id):
        return
    if creating or record is None or record.pk is None:
        raise HttpError(403, "임직원 등록은 관리자 화면에서만 할 수 있습니다.")
    if record.id != _self_employee_id_or_none(user, database.workspace_id):
        raise HttpError(403, "다른 임직원의 정보는 바꿀 수 없습니다.")
    changed = _changed_slugs(record, values)
    blocked = sorted(slug for slug in changed if slug not in SELF_EDITABLE_SLUGS)
    if blocked:
        raise HttpError(
            403,
            "본인 임직원 정보는 연락처와 위치만 바꿀 수 있습니다. 나머지는 관리자에게 요청하세요.",
        )


# 본인 신청 기록입니다. 값(guard)뿐 아니라 본문도 본인 것만 고칩니다.
OWNED_RECORD_SLUGS: dict[str, str] = {
    "attendance": "employee",
    "leave": "employee",
    "trip": "applicant",
    "expense_request": "employee",
    "purchase_request": "employee",
}


def guard_record_body(user, record: Record, source: str = RecordActivity.Source.USER) -> None:
    """임직원 행과 개인 신청 기록의 본문(블록)은 본인 것이거나 관리자 화면일 때만 고칩니다."""
    database = record.database
    slug = database.slug
    if slug != EMPLOYEES_SLUG and slug not in OWNED_RECORD_SLUGS:
        return
    if source == RecordActivity.Source.USER and is_employee_admin(user, database.workspace_id):
        return
    self_id = _self_employee_id_or_none(user, database.workspace_id)
    if slug == EMPLOYEES_SLUG:
        if record.id != self_id:
            raise HttpError(403, "다른 임직원의 정보는 바꿀 수 없습니다.")
        return
    owners = _relation_ids(record, OWNED_RECORD_SLUGS[slug])
    if owners and self_id not in owners:
        raise HttpError(403, "다른 사람의 기록 본문은 바꿀 수 없습니다.")


def _relation_ids(record: Record, slug: str) -> list[int]:
    from leave.guard import _safe_ids
    from workspace.models import PropertyValue

    raw = (
        PropertyValue.objects.filter(record=record, property__slug=slug)
        .values_list("json_value", flat=True)
        .first()
    )
    return _safe_ids(raw)


def reject_member_employee_delete(user, record: Record) -> None:
    if record.database.slug != EMPLOYEES_SLUG:
        return
    if is_employee_admin(user, record.database.workspace_id):
        return
    raise HttpError(403, "임직원 기록은 관리자만 삭제할 수 있습니다.")


def _changed_slugs(record: Record, values: dict[str, Any]) -> list[str]:
    """그대로 다시 보낸 값은 빼고 실제로 바뀌는 속성만 돌려줍니다."""
    from workspace.utils import export_values

    stored = export_values(record)
    stored.setdefault("title", record.title)
    return [slug for slug, raw in values.items() if _plain(raw) != _plain(stored.get(slug))]


def _plain(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, list):
        return ",".join(_plain(item) for item in value)
    if isinstance(value, dict):
        return _plain(value.get("name") or value.get("title") or value.get("id"))
    return str(value).strip()


def _self_employee_id_or_none(user, workspace_id: int) -> int | None:
    from attendance.guard import _self_employee_id

    try:
        return _self_employee_id(user, workspace_id)
    except HttpError:
        return None
