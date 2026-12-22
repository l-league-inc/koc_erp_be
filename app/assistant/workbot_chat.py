"""워크봇 대화방입니다.

보낸 문장을 읽고 기존 워크봇을 지금 실행할지, 안내만 할지, 맞는 봇이 없어 새 초안을
돌려줄지 정합니다. 내 메시지와 워크봇 답은 사용자·워크스페이스마다 저장합니다.
"""

import logging
from typing import Any

from django.db import transaction
from ninja.errors import HttpError

from assistant import llm, workbot
from assistant.models import Workbot, WorkbotChatMessage, WorkbotRun
from workspace.models import RecordActivity, WorkspaceMember
from workspace.utils import get_membership

logger = logging.getLogger("django")

MAX_CONTENT = 2000
DEFAULT_PAGE_SIZE = 30
MAX_PAGE_SIZE = 100
_HISTORY = 10
_MAX_BOTS = 50
_Decision = WorkbotChatMessage.Decision


def serialize_message(message: WorkbotChatMessage) -> dict[str, Any]:
    run: WorkbotRun | None = message.run if message.run_id else None
    return {
        "id": message.id,
        "workspace_id": message.workspace_id,
        "role": message.role,
        "content": message.content,
        "decision": message.decision,
        "workbot_id": message.workbot_id,
        "run_id": message.run_id,
        "draft": message.draft,
        "run": workbot.serialize_run(run) if run is not None else None,
        "created_at": message.created_at,
    }


def list_messages(
    user,
    workspace_id: int | None,
    before_id: int | None = None,
    limit: int = DEFAULT_PAGE_SIZE,
) -> dict[str, Any]:
    """최근 메시지부터 돌려줍니다. 더 있으면 next_before_id로 이전 메시지를 이어 받습니다."""
    limit = max(1, min(int(limit or DEFAULT_PAGE_SIZE), MAX_PAGE_SIZE))
    messages = WorkbotChatMessage.objects.filter(user=user).select_related("run")
    if workspace_id is not None:
        get_membership(user, workspace_id)
        messages = messages.filter(workspace_id=workspace_id)
    else:
        messages = messages.filter(
            workspace_id__in=WorkspaceMember.objects.filter(user=user).values("workspace_id")
        )
    if before_id is not None:
        messages = messages.filter(id__lt=before_id)
    rows = list(messages.order_by("-id")[: limit + 1])
    has_more = len(rows) > limit
    rows = rows[:limit]
    return {
        "messages": [serialize_message(row) for row in rows],
        "next_before_id": rows[-1].id if has_more and rows else None,
    }


def _catalog(bots: list[Workbot]) -> str:
    if not bots:
        return "- 없음"
    lines = []
    for bot in bots:
        action = (bot.spec or {}).get("action") or ""
        instruction = " ".join((bot.instruction or "").split())[:200]
        description = " ".join((bot.description or "").split())[:200]
        state = "켜짐" if bot.enabled else "꺼짐"
        lines.append(
            f"- id={bot.id} | 이름={bot.name} | 동작={action} | 영역={bot.database_slug} | "
            f"{state} | 설명={description} | 지시={instruction}"
        )
    return "\n".join(lines)


def _route(text: str, bots: list[Workbot], history: list[WorkbotChatMessage], model: str) -> dict[str, Any]:
    messages: list[dict[str, Any]] = [
        {
            "role": "system",
            "content": (
                "당신은 KOC 워크봇 대화방의 안내자입니다. JSON으로만 답합니다. "
                "사용자 문장을 읽고 아래 워크봇 목록에서 그 일을 하는 워크봇을 고릅니다. "
                "키는 decision, workbot_id, reply입니다. decision은 넷 중 하나입니다. "
                "run: 목록의 워크봇이 요청한 일을 하고 사용자가 지금 하길 원합니다(예: 재고 확인해줘, 지금 돌려줘). "
                "select: 맞는 워크봇은 있지만 지금 실행하길 원하지 않습니다(예: 어떤 봇인지, 언제 도는지 묻기). "
                "draft: 목록에 맞는 워크봇이 없고 자동으로 하거나 반복할 업무를 요청했습니다. "
                "reply: 인사나 워크봇과 관계없는 말이거나 무엇을 원하는지 알 수 없습니다. "
                "workbot_id는 run과 select일 때 목록의 id이고 그 밖에는 null입니다. "
                "목록에 없는 id를 지어내지 않습니다. "
                "reply는 사용자에게 보여 줄 한국어 한두 문장입니다. "
                "run이면 무엇을 실행하는지, draft이면 새 워크봇을 제안한다는 것을 말합니다.\n"
                "워크봇 목록:\n"
                f"{_catalog(bots)}"
            ),
        }
    ]
    for item in history:
        role = "user" if item.role == WorkbotChatMessage.Role.USER else "assistant"
        messages.append({"role": role, "content": item.content})
    messages.append({"role": "user", "content": text})
    return llm.complete_json(messages, model=model)


def _workbot_id(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str) and value.strip().isdigit():
        return int(value.strip())
    return None


def _default_reply(decision: str, bot: Workbot | None) -> str:
    if decision == _Decision.RUN and bot is not None:
        return f"'{bot.name}' 워크봇을 지금 실행합니다."
    if decision == _Decision.SELECT and bot is not None:
        return f"'{bot.name}' 워크봇이 이 일을 합니다."
    if decision == _Decision.DRAFT:
        return "맞는 워크봇이 없어 새 워크봇 초안을 만들었습니다. 확인한 뒤 저장해 주세요."
    return "워크봇으로 할 일을 말씀해 주세요."


def decide(user, workspace_id: int, text: str, model: str) -> dict[str, Any]:
    """문장에 맞는 처리와 워크봇 또는 초안, 답 문장을 정합니다. 저장하지 않습니다."""
    bots = list(Workbot.objects.filter(workspace_id=workspace_id).order_by("-id")[:_MAX_BOTS])
    by_id = {bot.id: bot for bot in bots}
    history = list(
        WorkbotChatMessage.objects.filter(user=user, workspace_id=workspace_id).order_by("-id")[:_HISTORY]
    )[::-1]
    chosen = llm.use_model(user, model)
    parsed = _route(text, bots, history, chosen)

    decision = str(parsed.get("decision") or "").strip().lower()
    if decision not in _Decision.values:
        decision = _Decision.REPLY
    bot = by_id.get(_workbot_id(parsed.get("workbot_id")))
    if decision in {_Decision.RUN, _Decision.SELECT} and bot is None:
        decision = _Decision.DRAFT
    if decision not in {_Decision.RUN, _Decision.SELECT}:
        bot = None
    reply = str(parsed.get("reply") or "").strip()

    if decision == _Decision.RUN and bot is not None and not workbot.can_manage_bot(user, bot):
        decision = _Decision.SELECT
        reply = f"'{bot.name}' 워크봇은 만든 사람이나 관리자만 실행할 수 있습니다."

    draft: dict[str, Any] | None = None
    if decision == _Decision.DRAFT:
        try:
            draft = workbot.draft_workbot(user, workspace_id, text, chosen)
        except HttpError as exc:
            decision = _Decision.REPLY
            reply = f"새 워크봇 초안을 만들지 못했습니다. {exc.message}"
    return {
        "decision": decision,
        "workbot": bot,
        "draft": draft,
        "reply": (reply or _default_reply(decision, bot))[:MAX_CONTENT],
    }


def send_message(
    user,
    workspace_id: int,
    content: str,
    model: str = "",
    source: str = RecordActivity.Source.USER,
) -> dict[str, Any]:
    """문장을 저장하고 처리를 정해 워크봇 답을 저장합니다.

    run이면 실행 기록을 running으로 먼저 만들고 답에 연결한 뒤 뒤에서 실행합니다.
    모델 호출이 실패하면 아무것도 저장하지 않고 오류를 돌려줍니다.
    """
    text = (content or "").strip()
    if not text:
        raise HttpError(400, "메시지가 필요합니다.")
    if len(text) > MAX_CONTENT:
        raise HttpError(400, f"메시지는 {MAX_CONTENT}자 이하여야 합니다.")
    get_membership(user, workspace_id)
    outcome = decide(user, workspace_id, text, model)
    bot: Workbot | None = outcome["workbot"]

    with transaction.atomic():
        asked = WorkbotChatMessage.objects.create(
            user=user,
            workspace_id=workspace_id,
            role=WorkbotChatMessage.Role.USER,
            content=text,
        )
        run = workbot.begin_run(bot) if outcome["decision"] == _Decision.RUN and bot else None
        answer = WorkbotChatMessage.objects.create(
            user=user,
            workspace_id=workspace_id,
            role=WorkbotChatMessage.Role.ASSISTANT,
            content=outcome["reply"],
            decision=outcome["decision"],
            workbot=bot,
            run=run,
            draft=outcome["draft"],
        )
    if run is not None and bot is not None:
        workbot.launch_run(bot, user, run, source)
    return {"user_message": serialize_message(asked), "reply": serialize_message(answer)}
