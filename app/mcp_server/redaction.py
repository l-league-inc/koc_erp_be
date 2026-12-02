from typing import Any

_EXACT_KEYS = {"password", "access", "refresh", "token", "secret"}
_KEY_PARTS = ("password", "secret", "token", "refresh")


def is_sensitive_key(key: str) -> bool:
    lowered = key.lower().replace("-", "_")
    if lowered in _EXACT_KEYS:
        return True
    if any(part in lowered for part in _KEY_PARTS):
        return True
    if (
        lowered == "access"
        or lowered.endswith("_access")
        or lowered.startswith("access_")
        or "access_token" in lowered
    ):
        return True
    return False


# 데이터베이스·문서의 쓰기 권한 값(access)은 토큰이 아니므로 남깁니다.
_ACCESS_LEVELS = frozenset({"member", "admin"})
# MCP로 내 정보를 물을 때 돌려주는 필드입니다. 전화, 주소, 생년월일, 연동 키, 권한 값은 뺍니다.
ME_FIELDS: tuple[str, ...] = (
    "email",
    "name",
    "nickname",
    "is_employee",
    "unread_notification_count",
)


def _keep(key: str, item: Any) -> bool:
    if key == "access" and isinstance(item, str) and item in _ACCESS_LEVELS:
        return True
    return not is_sensitive_key(key)


def redact(value: Any) -> Any:
    """응답에서 비밀번호, 토큰, 시크릿 키를 제거합니다."""
    if isinstance(value, dict):
        return {
            str(key): redact(item)
            for key, item in value.items()
            if _keep(str(key), item)
        }
    if isinstance(value, list):
        return [redact(item) for item in value]
    return value


def omit_user_integer_ids(value: Any) -> Any:
    """email이 있는 사용자 객체에서 정수 id만 제거합니다. email과 name은 남깁니다."""
    if isinstance(value, list):
        return [omit_user_integer_ids(item) for item in value]
    if not isinstance(value, dict):
        return value
    cleaned = {str(key): omit_user_integer_ids(item) for key, item in value.items()}
    if "email" in cleaned and isinstance(cleaned.get("id"), int):
        cleaned.pop("id")
    return cleaned


def project_me(value: Any) -> Any:
    """내 정보 응답을 이름·이메일 같은 표시용 필드로 줄입니다."""
    if not isinstance(value, dict) or "email" not in value:
        return value
    return {key: value[key] for key in ME_FIELDS if key in value}
