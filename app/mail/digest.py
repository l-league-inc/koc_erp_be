"""워크스페이스 멤버들이 최근 받은 메일을 언어 모델로 요약합니다.

감시 스레드가 보관한 메일 머리글(MailMessage)만 씁니다. 같은 메일 묶음이면
MAIL_DIGEST_TTL_MINUTES 동안 저장해 둔 요약을 돌려주고 언어 모델을 다시 부르지 않습니다.
요약에 실패해도 대시보드가 깨지지 않도록 이전 요약을 stale로 돌려줍니다.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from django.conf import settings
from django.core.cache import cache
from django.db.models import Q, QuerySet
from django.utils import timezone
from ninja.errors import HttpError

from mail.models import MailDigest, MailMessage, UserMailAccount
from workspace.models import WorkspaceMember

logger = logging.getLogger("django")

WINDOW_HOURS = 24
PER_MEMBER = 20
_SNIPPET = 200
_LOCK_SECONDS = 120
NO_MAIL = "최근 24시간 동안 받은 메일이 없습니다."


@dataclass
class Digest:
    overall: str | None = None
    members: dict[int, str] = field(default_factory=dict)
    stale: bool = False
    generated_at: datetime | None = None


def recent_messages(workspace_id: int) -> QuerySet[MailMessage]:
    """워크스페이스 멤버의 인증된 계정으로 최근 24시간 동안 받은 메일입니다."""
    since = timezone.now() - timedelta(hours=WINDOW_HOURS)
    return MailMessage.objects.filter(
        account__in=member_accounts(workspace_id),
    ).filter(Q(sent_at__gte=since) | Q(sent_at__isnull=True, created_at__gte=since))


def member_accounts(workspace_id: int) -> QuerySet[UserMailAccount]:
    user_ids = WorkspaceMember.objects.filter(workspace_id=workspace_id).values("user_id")
    return UserMailAccount.objects.filter(user_id__in=user_ids, is_verified=True)


def team_digest(user, workspace_id: int, *, refresh: bool = False) -> Digest:
    messages = recent_messages(workspace_id).select_related("account", "account__user")
    newest_id = messages.order_by("-id").values_list("id", flat=True).first() or 0
    saved = MailDigest.objects.filter(workspace_id=workspace_id).first()
    if newest_id == 0:
        return Digest(overall=NO_MAIL, generated_at=timezone.now())
    if saved is not None and not refresh and _fresh(saved, newest_id):
        return _from_saved(saved, stale=False)
    lock = f"mail_digest_lock:{workspace_id}"
    if not cache.add(lock, 1, _LOCK_SECONDS):
        return _from_saved(saved, stale=True) if saved is not None else Digest(stale=True)
    try:
        return _summarize(user, workspace_id, messages, newest_id, saved)
    finally:
        cache.delete(lock)


def _fresh(saved: MailDigest, newest_id: int) -> bool:
    ttl = timedelta(minutes=int(getattr(settings, "MAIL_DIGEST_TTL_MINUTES", 30)))
    return saved.last_message_id == newest_id and saved.updated_at >= timezone.now() - ttl


def _summarize(
    user,
    workspace_id: int,
    messages: QuerySet[MailMessage],
    newest_id: int,
    saved: MailDigest | None,
) -> Digest:
    from assistant import llm

    grouped = _grouped(messages)
    model = llm.selected_model(user)
    try:
        parsed = llm.complete_json(_prompt(grouped), model=model)
    except HttpError:
        logger.warning("mail digest failed workspace=%s", workspace_id)
        return _from_saved(saved, stale=True) if saved is not None else Digest(stale=True)
    summary = _clean(parsed, set(grouped))
    digest, _ = MailDigest.objects.update_or_create(
        workspace_id=workspace_id,
        defaults={"summary": summary, "last_message_id": newest_id, "model": model},
    )
    return _from_saved(digest, stale=False)


def _grouped(messages: QuerySet[MailMessage]) -> dict[int, dict[str, Any]]:
    grouped: dict[int, dict[str, Any]] = {}
    for message in messages.order_by("-sent_at", "-id"):
        owner = message.account.user
        entry = grouped.setdefault(
            owner.id,
            {"user_id": owner.id, "name": owner.name or owner.email, "messages": []},
        )
        if len(entry["messages"]) >= PER_MEMBER:
            continue
        entry["messages"].append(
            {
                "subject": message.subject,
                "sender": message.sender,
                "importance": message.importance,
                "snippet": message.snippet[:_SNIPPET],
            }
        )
    return grouped


def _prompt(grouped: dict[int, dict[str, Any]]) -> list[dict[str, Any]]:
    return [
        {
            "role": "system",
            "content": (
                "당신은 KOC 사내 메일 비서입니다. JSON으로만 답합니다. "
                "멤버별로 최근 24시간 동안 받은 메일 머리글이 주어집니다. "
                "키는 overall과 members입니다. "
                "overall은 팀 전체에서 오늘 챙겨야 할 일을 한국어 2~3문장으로 요약합니다. "
                "members는 [{\"user_id\": 정수, \"summary\": 문자열}] 목록이고, "
                "summary는 그 멤버 메일을 한국어 1~2문장으로 요약합니다. "
                "importance가 urgent인 메일을 먼저 다룹니다. "
                "주어진 내용에 없는 사실을 만들지 않고, 비밀번호·계좌번호 같은 민감한 값은 옮기지 않습니다."
            ),
        },
        {
            "role": "user",
            "content": json.dumps(list(grouped.values()), ensure_ascii=False),
        },
    ]


def _clean(parsed: dict[str, Any], user_ids: set[int]) -> dict[str, Any]:
    overall = str(parsed.get("overall") or "").strip()
    members: list[dict[str, Any]] = []
    raw = parsed.get("members")
    for item in raw if isinstance(raw, list) else []:
        if not isinstance(item, dict):
            continue
        try:
            user_id = int(item.get("user_id"))
        except (TypeError, ValueError):
            continue
        text = str(item.get("summary") or "").strip()
        if user_id in user_ids and text:
            members.append({"user_id": user_id, "summary": text})
    return {"overall": overall, "members": members}


def _from_saved(saved: MailDigest, *, stale: bool) -> Digest:
    summary = saved.summary or {}
    members: dict[int, str] = {}
    for item in summary.get("members") or []:
        try:
            members[int(item["user_id"])] = str(item.get("summary") or "")
        except (KeyError, TypeError, ValueError):
            continue
    return Digest(
        overall=str(summary.get("overall") or "") or None,
        members=members,
        stale=stale,
        generated_at=saved.updated_at,
    )
