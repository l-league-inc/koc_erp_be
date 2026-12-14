"""업무 가이드 패널 상태입니다.

대화 응답마다 지금 처리 중인 고정 스킬(skill), 지금까지 파악한 값(collected),
이번 답변에서 되묻는 항목(asking)을 정하고 대화에 마지막 값을 남깁니다.
화면 표시용이며 레코드·초안 저장과는 무관합니다.
"""

import json
from dataclasses import dataclass, field
from typing import Any, Optional

from assistant import skillbook
from assistant.models import AgentSession, ProposedAction

TOOL_NAME = "update_guide"
_COLLECTED_KEY_LIMIT = 50
_ASKING_LIMIT = 20
_KEY_LENGTH_LIMIT = 64
_COLLECTED_BYTES_LIMIT = 20_000

# 고정 스킬이 만드는 레코드 초안의 영역입니다.
_RECORD_SKILLS: dict[str, str] = {
    "attendance": "attendance",
    "leave": "leave",
    "daily": "schedule",
    "quotes": "quote",
    "trip": "travel",
    "after_service": "after_service",
}
_KIND_SKILLS: dict[str, str] = {
    ProposedAction.Kind.CREATE_ESTIMATE: "estimate",
    ProposedAction.Kind.CREATE_REPAIR: "repair",
    ProposedAction.Kind.SEND_MAIL: "mail",
}

TOOL: dict[str, Any] = {
    "type": "function",
    "function": {
        "name": TOOL_NAME,
        "description": (
            "업무 가이드 화면에 진행 상태를 알립니다. 저장이나 초안과 무관한 표시용입니다. "
            "고정 스킬 절차를 따르는 동안에는 답하기 전에 매번 호출합니다. "
            "collected는 이 업무에서 지금까지 파악한 값 전체이고, asking은 이번 답변에서 사용자에게 묻는 항목 키입니다. "
            "고정 스킬과 무관한 일로 넘어가면 skill을 빈 문자열로 호출합니다."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "skill": {"type": "string", "enum": [*skillbook.BUNDLED_NAMES, ""]},
                "collected": {"type": "object"},
                "asking": {"type": "array", "items": {"type": "string"}},
            },
            "required": ["skill", "collected", "asking"],
            "additionalProperties": False,
        },
    },
}


@dataclass
class GuideState:
    skill: Optional[str] = None
    collected: dict[str, Any] = field(default_factory=dict)
    asking: list[str] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        return {"skill": self.skill, "collected": self.collected, "asking": self.asking}


@dataclass
class GuideTurn:
    """한 번의 메시지 처리에서 모델이 알린 가이드 값과 읽은 고정 스킬입니다."""

    reported: Optional[GuideState] = None
    viewed_skill: Optional[str] = None

    def report(self, arguments: Any) -> dict[str, Any]:
        if not isinstance(arguments, dict):
            arguments = {}
        self.reported = GuideState(
            skill=_bundled_skill(arguments.get("skill")),
            collected=_clean_collected(arguments.get("collected")),
            asking=_clean_asking(arguments.get("asking")),
        )
        return {"ok": True}

    def viewed(self, name: Any) -> None:
        skill = _bundled_skill(name)
        if skill is not None:
            self.viewed_skill = skill


def _bundled_skill(value: Any) -> Optional[str]:
    name = str(value or "").strip()
    return name if name in skillbook.bundled_names() else None


def _is_empty(value: Any) -> bool:
    return value is None or value == "" or value == [] or value == {}


def _clean_collected(raw: Any) -> dict[str, Any]:
    if not isinstance(raw, dict):
        return {}
    cleaned: dict[str, Any] = {}
    for key, value in raw.items():
        name = str(key).strip()
        if not name or len(name) > _KEY_LENGTH_LIMIT or _is_empty(value):
            continue
        cleaned[name] = value
        if len(cleaned) >= _COLLECTED_KEY_LIMIT:
            break
    try:
        encoded = json.dumps(cleaned, ensure_ascii=False)
    except (TypeError, ValueError):
        return {}
    if len(encoded.encode("utf-8")) > _COLLECTED_BYTES_LIMIT:
        return {}
    return cleaned


def _clean_asking(raw: Any) -> list[str]:
    if not isinstance(raw, list):
        return []
    asking: list[str] = []
    for item in raw:
        name = str(item or "").strip()
        if not name or len(name) > _KEY_LENGTH_LIMIT or name in asking:
            continue
        asking.append(name)
        if len(asking) >= _ASKING_LIMIT:
            break
    return asking


def current(session: AgentSession) -> GuideState:
    skill = _bundled_skill(session.guide_skill)
    if skill is None:
        return GuideState()
    return GuideState(
        skill=skill,
        collected=dict(session.guide_collected or {}),
        asking=list(session.guide_asking or []),
    )


def _draft_skill(action: ProposedAction) -> Optional[str]:
    if action.kind in _KIND_SKILLS:
        return _KIND_SKILLS[action.kind]
    if action.kind in {ProposedAction.Kind.CREATE_RECORD, ProposedAction.Kind.UPDATE_RECORD}:
        slug = str((action.payload or {}).get("database_slug") or "")
        return _RECORD_SKILLS.get(slug)
    return None


def _draft_values(action: ProposedAction) -> dict[str, Any]:
    payload = action.payload or {}
    if action.kind in {ProposedAction.Kind.CREATE_RECORD, ProposedAction.Kind.UPDATE_RECORD}:
        values = dict(payload.get("values") or {})
        if payload.get("title"):
            values.setdefault("title", payload["title"])
        return _clean_collected(values)
    if action.kind in _KIND_SKILLS:
        # stock은 서버가 계산한 재고 안내라 사용자가 말한 값이 아닙니다.
        return _clean_collected({key: value for key, value in payload.items() if key != "stock"})
    return {}


def resolve(previous: GuideState, turn: GuideTurn, actions: list[ProposedAction]) -> GuideState:
    """이번 응답의 가이드 상태를 정합니다.

    모델이 알렸으면 그 값을 쓰고, 알리지 않았으면 이번에 읽은 고정 스킬이나 직전 상태를 이어 갑니다.
    되묻는 항목은 모델이 알린 이번 답변 것만 씁니다.
    이번에 만든 초안의 값은 비어 있는 키만 채웁니다. 모델이 알린 표시용 이름(거래처명 등)을 id로 덮지 않습니다.
    """
    if turn.reported is not None:
        state = GuideState(
            skill=turn.reported.skill,
            collected=dict(turn.reported.collected),
            asking=list(turn.reported.asking),
        )
    elif turn.viewed_skill is not None and turn.viewed_skill != previous.skill:
        state = GuideState(skill=turn.viewed_skill)
    else:
        state = GuideState(skill=previous.skill, collected=dict(previous.collected))
    for action in actions:
        skill = _draft_skill(action)
        if skill is None:
            continue
        if state.skill is None:
            state.skill = skill
        if skill != state.skill:
            continue
        for key, value in _draft_values(action).items():
            state.collected.setdefault(key, value)
    if state.skill is None:
        return GuideState()
    return state


def save(session: AgentSession, state: GuideState) -> None:
    """대화에 마지막 가이드 상태를 적습니다. 호출한 쪽이 session을 저장합니다."""
    session.guide_skill = state.skill or ""
    session.guide_collected = state.collected
    session.guide_asking = state.asking


def prompt_section(session: AgentSession) -> str:
    state = current(session)
    lines = [
        "업무 가이드: 고정 스킬 절차를 따르는 동안에는 답하기 전에 매번 update_guide를 호출합니다. "
        "다른 도구와 같은 차례에 호출해도 됩니다. "
        "skill은 그 고정 스킬 이름입니다. "
        "collected는 이 업무에서 지금까지 파악한 값 전체이며, 사용자가 말했거나 조회로 정한 값만 넣고 지어내지 않습니다. "
        "레코드 스킬의 키는 get_database_schema의 속성 slug와 title입니다. "
        "관계·사람 칸은 화면에 보일 이름 문자열로 넣습니다. "
        "estimate의 키는 propose_create_estimate 인자 이름이고 장비는 devices 배열에 항목 키로 넣습니다. "
        "repair의 키는 propose_create_repair 인자 이름이고 장비는 devices, 부품은 그 안의 parts 배열에 넣습니다. "
        "mail의 키는 to, subject, body입니다. "
        "asking은 이번 답변에서 사용자에게 묻는 항목의 키 목록이고, 장비 항목은 part_unit_price처럼 항목 키를 그대로 씁니다. "
        "묻지 않으면 빈 배열입니다. 고정 스킬과 무관한 일로 넘어가면 skill을 빈 문자열로 호출합니다."
    ]
    if state.skill:
        lines.append(
            "직전 가이드 상태입니다. "
            f"skill {state.skill}, collected {json.dumps(state.collected, ensure_ascii=False)}, "
            f"asking {json.dumps(state.asking, ensure_ascii=False)}. "
            "같은 업무가 이어지면 이 값에 새로 파악한 값을 더해 알립니다. "
            "초안이 확정된 뒤 새 업무를 시작하면 collected를 새로 채웁니다."
        )
    return "\n".join(lines)
