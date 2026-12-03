"""로그인을 막은 계정에 보여 줄 문구를 고릅니다.

비밀번호가 맞을 때만 사유를 알려 줍니다. 틀리면 None을 돌려줘서
호출한 쪽이 기존처럼 "이메일 또는 비밀번호가 일치하지 않습니다."로 답하게 합니다.
계정이 있는지 밖에서 알아낼 수 없게 하려는 것입니다.

- 퇴사(`is_active=False`): 임직원 퇴사 처리로 로그인이 막힌 계정입니다.
- 정지(`status=S`, 활성): 시스템 관리자가 정지한 계정입니다.
"""

from typing import Any

from asgiref.sync import sync_to_async
from django.contrib.auth import get_user_model

RESIGNED_MESSAGE = "퇴사 처리되어 로그인할 수 없습니다. 관리자에게 문의하세요."
SUSPENDED_MESSAGE = "관리자에 의해 정지된 계정입니다. 관리자에게 문의하세요."
BLOCKED_STATUS_CODE = 403


def blocked_reason(user: Any) -> str | None:
    """이미 비밀번호를 확인한 계정이 로그인할 수 없으면 그 문구를 돌려줍니다."""
    User = get_user_model()
    if not user.is_active:
        return RESIGNED_MESSAGE
    if user.status == User.UserStatusChoice.SUSPENDED:
        return SUSPENDED_MESSAGE
    return None


def blocked_login_message(email: str, password: str) -> str | None:
    """인증에 실패한 이메일·비밀번호가 막힌 계정의 것이면 문구를, 아니면 None을 돌려줍니다."""
    User = get_user_model()
    try:
        user = User._default_manager.get_by_natural_key(str(email or "").strip())
    except User.DoesNotExist:
        return None
    if not user.check_password(password):
        return None
    return blocked_reason(user)


ablocked_login_message = sync_to_async(blocked_login_message)
