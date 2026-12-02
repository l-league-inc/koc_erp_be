"""로그인 계정과 임직원 행을 이름으로 이어 붙일 때의 안전장치입니다.

사내 이메일과 로그인 이메일이 다를 수 있어 이름 매칭을 남겨 두지만,
이름은 본인이 바꿀 수 있으므로 다음 행은 이름으로 잡지 않습니다.

- 다른 계정의 이메일이 적힌 행: 그 계정의 행입니다.
- 같은 워크스페이스에 같은 이름의 다른 멤버가 있을 때: 누구 행인지 이름만으로 알 수 없습니다.
"""

from dataclasses import dataclass

from django.contrib.auth import get_user_model

from workspace.models import PropertyValue, WorkspaceMember


@dataclass(frozen=True)
class NameMatch:
    record_ids: list[int]
    ambiguous: bool = False


def claimable_by_name(user, workspace_id: int, record_ids: list[int]) -> NameMatch:
    """이름으로 찾은 임직원 행 중 이 계정의 것일 수 있는 행만 남깁니다."""
    if not record_ids:
        return NameMatch([])
    name = str(getattr(user, "name", "") or "").strip()
    namesakes = (
        WorkspaceMember.objects.filter(workspace_id=workspace_id, user__name=name)
        .exclude(user_id=user.id)
        .exists()
    )
    if namesakes:
        return NameMatch([], ambiguous=True)
    own_email = str(getattr(user, "email", "") or "").strip().lower()
    emails = {
        record_id: str(email or "").strip().lower()
        for record_id, email in PropertyValue.objects.filter(
            record_id__in=record_ids,
            property__slug="email",
        ).values_list("record_id", "text_value")
    }
    others = {email for email in emails.values() if email and email != own_email}
    User = get_user_model()
    taken = set()
    for email in others:
        if User.objects.filter(email__iexact=email).exclude(id=user.id).exists():
            taken.add(email)
    kept = [record_id for record_id in record_ids if emails.get(record_id, "") not in taken]
    return NameMatch(kept)
