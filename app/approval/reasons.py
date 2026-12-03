"""결재 반려 사유 칸을 다룹니다.

휴가·지출 신청·구매 요청·출장 신청은 `reject_reason`(반려사유), 근무 기록의 야근은
`overtime_reject_reason`(야근반려사유) 텍스트 칸에 남깁니다.

- 반려 사유는 관리자만 적습니다. 멤버 경로(멤버, MCP·에이전트)에서 바꾸면 403입니다.
- 반려하면서 사유를 주면 그 값을 넣고, 승인하면 남아 있던 사유를 비웁니다.
- 복제한 신청은 사유를 가져오지 않습니다.
"""

from typing import Any

from ninja.errors import HttpError

from workspace.models import Property, PropertyValue, Record

REJECT_REASON_SLUG = "reject_reason"
REJECT_REASON_NAME = "반려사유"
OVERTIME_REJECT_REASON_SLUG = "overtime_reject_reason"
OVERTIME_REJECT_REASON_NAME = "야근반려사유"
MAX_REASON_LENGTH = 500

APPROVED = "승인"
REJECTED = "반려"


def ensure_reason_property(database, slug: str = REJECT_REASON_SLUG, name: str = REJECT_REASON_NAME) -> Property:
    prop = database.properties.filter(slug=slug).first()
    if prop is not None:
        return prop
    position = database.properties.order_by("-position").values_list("position", flat=True).first() or 0
    return Property.objects.create(
        database=database,
        name=name,
        slug=slug,
        type=Property.Type.TEXT,
        config={},
        position=position + 1,
    )


def clean_reason(raw: Any) -> str:
    text = str(raw or "").strip()
    if len(text) > MAX_REASON_LENGTH:
        raise HttpError(400, f"반려 사유는 {MAX_REASON_LENGTH}자 이하입니다.")
    return text


def stored_reason(record: Record | None, slug: str = REJECT_REASON_SLUG) -> str:
    if record is None or record.pk is None:
        return ""
    text = (
        PropertyValue.objects.filter(record=record, property__slug=slug)
        .values_list("text_value", flat=True)
        .first()
    )
    return str(text or "").strip()


def decision_values(
    record: Record,
    decision: str,
    reason: str,
    slug: str = REJECT_REASON_SLUG,
) -> dict[str, Any]:
    """결정 서비스가 상태와 함께 저장할 반려 사유 값입니다. 바꿀 것이 없으면 빈 dict입니다."""
    if decision == REJECTED:
        text = clean_reason(reason)
        return {slug: text} if text or stored_reason(record, slug) else {}
    if decision == APPROVED and stored_reason(record, slug):
        return {slug: None}
    return {}


def reject_member_reason_write(record: Record | None, values: dict[str, Any], slug: str = REJECT_REASON_SLUG) -> None:
    """멤버 경로가 반려 사유를 바꾸려 하면 막습니다. 표에서 그대로 다시 보낸 값은 통과합니다."""
    if slug not in values:
        return
    if clean_reason(values[slug]) != stored_reason(record, slug):
        raise HttpError(403, "반려 사유는 관리자만 적을 수 있습니다.")


def incoming_reason(record: Record | None, values: dict[str, Any], slug: str = REJECT_REASON_SLUG) -> str:
    """이번 저장 뒤 남을 반려 사유입니다."""
    if slug in values:
        return clean_reason(values[slug])
    return stored_reason(record, slug)


def with_reason(message: str, status: str, reason: str) -> str:
    if status != REJECTED or not reason:
        return message
    return f"{message} 사유: {reason}"
