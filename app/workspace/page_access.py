"""직원별로 숨긴 페이지입니다.

관리자가 멤버마다 숨길 페이지 키를 저장하고, 조회 경로가 그 데이터베이스·페이지·레코드를 막습니다.
키는 화면과 같은 두 가지입니다.

- `section:{키}`: 사이드바 대분류. 같은 section_slug의 데이터베이스와 그 폴더 아래 페이지를 함께 숨깁니다.
- `database:{id}`: 데이터베이스 하나와 그 페이지, 연결 보기입니다.

소유자와 관리자는 저장된 값과 상관없이 모두 봅니다.
출퇴근·휴가·결재처럼 본인 범위로 이미 제한된 전용 기능은 `unrestricted()` 안에서 실행해,
페이지를 숨겨도 계속 쓸 수 있습니다.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any

from asgiref.sync import async_to_sync
from channels.layers import get_channel_layer
from django.db import transaction
from ninja.errors import HttpError

from workspace.models import Database, Page, WorkspaceMember

FULL_ACCESS_ROLES = {WorkspaceMember.Role.OWNER, WorkspaceMember.Role.ADMIN}
# 대분류(hr)에 속하지만 사이드바에 따로 있는 데이터베이스입니다. 화면 spaces.js의
# STANDALONE_DATABASE_SLUGS와 같고, 자기 database 키로만 숨깁니다.
STANDALONE_DATABASE_SLUGS = frozenset({"employees", "attendance"})
# 대분류 메뉴가 slug로 바로 여는 데이터베이스입니다(spaces.js의 preferSlug). 묶음 값과 상관없이 그 대분류입니다.
SECTION_OF_SLUG = {"daily": "daily", "inventory": "purchase"}
MAX_KEYS = 500
HIDDEN_MESSAGE = "볼 수 없는 페이지입니다. 관리자에게 권한을 요청하세요."

_KEY = re.compile(r"^(?:section:(?P<section>[a-z][a-z0-9_]{0,49})|database:(?P<database>[1-9][0-9]{0,17}))$")
_unrestricted: ContextVar[bool] = ContextVar("workspace_page_access_unrestricted", default=False)


@dataclass(frozen=True)
class Hidden:
    database_ids: frozenset[int] = frozenset()
    page_ids: frozenset[int] = frozenset()


_NOTHING = Hidden()


@contextmanager
def unrestricted() -> Iterator[None]:
    """숨긴 페이지를 따지지 않고 실행합니다. 본인 범위를 스스로 확인하는 전용 기능만 씁니다."""
    token = _unrestricted.set(True)
    try:
        yield
    finally:
        _unrestricted.reset(token)


# ── 숨긴 대상 계산 ─────────────────────────────────────────────────────


def _split(keys: Iterable[str]) -> tuple[set[str], set[int]]:
    sections: set[str] = set()
    database_ids: set[int] = set()
    for key in keys:
        match = _KEY.match(key) if isinstance(key, str) else None
        if match is None:
            continue
        if match["section"]:
            sections.add(match["section"])
        else:
            database_ids.add(int(match["database"]))
    return sections, database_ids


def _resolve(workspace_id: int, keys: Iterable[str]) -> Hidden:
    """키를 실제 데이터베이스·페이지 id로 풉니다. 숨긴 페이지의 하위 페이지도 숨깁니다."""
    sections, database_ids = _split(keys)
    if not sections and not database_ids:
        return _NOTHING
    databases = list(
        Database.objects.filter(workspace_id=workspace_id).values_list(
            "id", "slug", "section_slug"
        )
    )
    standalone = {row_id for row_id, slug, _section in databases if slug in STANDALONE_DATABASE_SLUGS}
    for row_id, slug, section in databases:
        # 묶음이 없는 시드 데이터베이스(hr, daily 등)는 자기 slug가 대분류 키입니다.
        if row_id not in standalone and {section or slug, SECTION_OF_SLUG.get(slug)} & sections:
            database_ids.add(row_id)

    pages = {
        row["id"]: row
        for row in Page.objects.filter(workspace_id=workspace_id).values(
            "id", "parent_id", "kind", "slug", "database_id"
        )
    }
    hidden_pages: dict[int, bool] = {}

    def is_hidden(page_id: int) -> bool:
        if page_id in hidden_pages:
            return hidden_pages[page_id]
        hidden_pages[page_id] = False  # 부모가 서로를 가리켜도 멈춥니다.
        page = pages[page_id]
        if page["kind"] == Page.Kind.FOLDER:
            own = page["slug"] in sections
        else:
            own = page["database_id"] in database_ids
        inherits = page["kind"] != Page.Kind.DATABASE or page["database_id"] not in standalone
        parent_id = page["parent_id"]
        result = own or (inherits and parent_id in pages and is_hidden(parent_id))
        hidden_pages[page_id] = result
        return result

    page_ids = {page_id for page_id in pages if is_hidden(page_id)}
    nested = {
        pages[page_id]["database_id"]
        for page_id in page_ids
        if pages[page_id]["kind"] == Page.Kind.DATABASE and pages[page_id]["database_id"]
    }
    if nested - database_ids:
        # 숨긴 폴더 안의 데이터베이스를 다른 곳에서 여는 연결 보기도 함께 숨깁니다.
        database_ids |= nested
        hidden_pages.clear()
        page_ids = {page_id for page_id in pages if is_hidden(page_id)}
    return Hidden(frozenset(database_ids), frozenset(page_ids))


def hidden_for(user, workspace_id: int) -> Hidden:
    if _unrestricted.get():
        return _NOTHING
    keys = (
        WorkspaceMember.objects.filter(
            user=user, workspace_id=workspace_id, role=WorkspaceMember.Role.MEMBER
        )
        .values_list("hidden_pages", flat=True)
        .first()
    )
    return _resolve(workspace_id, keys) if keys else _NOTHING


def hidden_database_ids(user) -> set[int]:
    """사용자가 속한 모든 워크스페이스에서 숨긴 데이터베이스입니다."""
    if _unrestricted.get():
        return set()
    found: set[int] = set()
    rows = (
        WorkspaceMember.objects.filter(user=user, role=WorkspaceMember.Role.MEMBER)
        .exclude(hidden_pages=[])
        .values_list("workspace_id", "hidden_pages")
    )
    for workspace_id, keys in rows:
        found |= _resolve(workspace_id, keys).database_ids
    return found


def is_hidden_slug(user, slug: str) -> bool:
    """slug로 찾는 데이터베이스가 이 사용자에게 숨겨져 있는지 봅니다."""
    hidden = hidden_database_ids(user)
    return bool(hidden) and Database.objects.filter(id__in=hidden, slug=slug).exists()


def require_visible_database(user, database: Database) -> None:
    if database.id in hidden_for(user, database.workspace_id).database_ids:
        raise HttpError(403, HIDDEN_MESSAGE)


def require_visible_page(user, page: Page) -> None:
    hidden = hidden_for(user, page.workspace_id)
    if page.id in hidden.page_ids or page.database_id in hidden.database_ids:
        raise HttpError(403, HIDDEN_MESSAGE)
    if page.deleted_at is not None and page.parent_id in hidden.page_ids:
        # 휴지통에 있는 페이지는 트리에 없으므로 부모로 판단합니다.
        raise HttpError(403, HIDDEN_MESSAGE)


# ── 저장과 조회 ────────────────────────────────────────────────────────


def _require_manager(user, workspace_id: int) -> None:
    from workspace.utils import get_membership

    if get_membership(user, workspace_id).role not in FULL_ACCESS_ROLES:
        raise HttpError(403, "페이지 권한은 관리자만 볼 수 있습니다.")


def _live_keys(workspace_id: int, keys: Iterable[str]) -> list[str]:
    """지워진 데이터베이스 키를 뺀 목록입니다."""
    _sections, wanted = _split(keys)
    live = (
        set(Database.objects.filter(workspace_id=workspace_id, id__in=wanted).values_list("id", flat=True))
        if wanted
        else set()
    )
    return [
        key
        for key in keys
        if not key.startswith("database:") or int(key.removeprefix("database:")) in live
    ]


def _clean_keys(workspace_id: int, raw: Iterable[str]) -> list[str]:
    keys = sorted({str(key).strip() for key in raw})
    if len(keys) > MAX_KEYS:
        raise HttpError(400, f"숨긴 페이지는 {MAX_KEYS}개까지 저장할 수 있습니다.")
    for key in keys:
        if _KEY.match(key) is None:
            raise HttpError(400, f"페이지 키는 section:키 또는 database:id입니다: {key[:60]}")
    _sections, wanted = _split(keys)
    known = set(
        Database.all_objects.filter(workspace_id=workspace_id, id__in=wanted).values_list("id", flat=True)
    )
    unknown = sorted(wanted - known)
    if unknown:
        raise HttpError(400, f"이 워크스페이스에 없는 데이터베이스입니다: {unknown[0]}")
    # 화면을 연 사이 지워진 데이터베이스는 오류로 막지 않고 뺍니다.
    return _live_keys(workspace_id, keys)


def _serialize(member: WorkspaceMember) -> dict[str, Any]:
    full = member.role in FULL_ACCESS_ROLES
    return {
        "user_id": member.user_id,
        "name": member.user.name or "",
        "role": member.role,
        "full_access": full,
        "hidden": [] if full else _live_keys(member.workspace_id, member.hidden_pages or []),
    }


def list_page_access(user, workspace_id: int) -> list[dict[str, Any]]:
    _require_manager(user, workspace_id)
    members = WorkspaceMember.objects.filter(workspace_id=workspace_id).select_related("user")
    return [_serialize(member) for member in members.order_by("id")]


def my_page_access(user, workspace_id: int) -> dict[str, Any]:
    from workspace.utils import get_membership

    return _serialize(get_membership(user, workspace_id))


@transaction.atomic
def save_page_access(user, workspace_id: int, changes: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """보낸 멤버의 목록만 통째로 바꿉니다. 하나라도 잘못되면 아무것도 저장하지 않습니다."""
    _require_manager(user, workspace_id)
    wanted = {int(item["user_id"]): item["hidden"] for item in changes}
    if len(wanted) != len(changes):
        raise HttpError(400, "같은 멤버를 두 번 보낼 수 없습니다.")
    members = {
        member.user_id: member
        for member in WorkspaceMember.objects.select_for_update(of=("self",))
        .select_related("user")
        .filter(workspace_id=workspace_id, user_id__in=wanted)
        .order_by("id")
    }
    changed: list[int] = []
    for user_id, raw in wanted.items():
        member = members.get(user_id)
        if member is None:
            raise HttpError(404, "워크스페이스 멤버를 찾을 수 없습니다.")
        if member.role in FULL_ACCESS_ROLES:
            if raw:
                raise HttpError(400, "소유자와 관리자는 모든 페이지를 봅니다. 숨길 수 없습니다.")
            continue
        keys = _clean_keys(workspace_id, raw)
        if keys == member.hidden_pages:
            continue
        member.hidden_pages = keys
        member.save(update_fields=["hidden_pages", "updated_at"])
        changed.append(user_id)
    _announce(workspace_id, changed, user.id)
    return list_page_access(user, workspace_id)


def _announce(workspace_id: int, user_ids: list[int], actor_id: int) -> None:
    """화면에 변경을 알리고, 이미 열린 문서방은 권한을 다시 확인하게 합니다."""
    from workspace.events import publish_workspace_event

    for user_id in user_ids:
        publish_workspace_event(workspace_id, "page_access", "updated", user_id, actor_id)

    def _send() -> None:
        layer = get_channel_layer()
        if layer is None:
            return
        for user_id in user_ids:
            async_to_sync(layer.group_send)(collab_user_group(user_id), {"type": "page.access.changed"})

    if user_ids:
        transaction.on_commit(_send)


def collab_user_group(user_id: int) -> str:
    return f"collab_user_{user_id}"
