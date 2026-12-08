"""워크스페이스 회사 기본정보(세금계산서 칸) 정리와 검증입니다."""

import re
from collections.abc import Callable
from typing import Any

from django.core.exceptions import ValidationError
from django.core.validators import validate_email
from ninja.errors import HttpError

from workspace.models import WORKSPACE_INFO_FIELDS, Workspace

BUSINESS_NUMBER_WEIGHTS: tuple[int, ...] = (1, 3, 7, 1, 3, 7, 1, 3, 5)
PHONE_PATTERN = re.compile(r"^[0-9+\-() ]+$")


def _clean_text(value: str, *, label: str, max_length: int | None) -> str:
    cleaned = value.strip()
    if max_length is not None and len(cleaned) > max_length:
        raise HttpError(400, f"{label}은(는) {max_length}자 이하로 입력해 주세요.")
    return cleaned


def _is_valid_business_number(digits: str) -> bool:
    numbers = [int(char) for char in digits]
    total = sum(n * w for n, w in zip(numbers[:9], BUSINESS_NUMBER_WEIGHTS))
    total += (numbers[8] * 5) // 10
    return (10 - total % 10) % 10 == numbers[9]


def clean_business_number(value: str) -> str:
    """하이픈 유무와 상관없이 받아 `000-00-00000`으로 저장합니다."""
    raw = value.strip()
    if not raw:
        return ""
    digits = re.sub(r"[\s-]", "", raw)
    if not digits.isdigit() or len(digits) != 10:
        raise HttpError(400, "사업자등록번호는 숫자 10자리로 입력해 주세요.")
    if not _is_valid_business_number(digits):
        raise HttpError(400, "사업자등록번호가 올바르지 않습니다. 번호를 다시 확인해 주세요.")
    return f"{digits[:3]}-{digits[3:5]}-{digits[5:]}"


def _email_cleaner(label: str) -> Callable[[str], str]:
    def _clean(value: str) -> str:
        cleaned = _clean_text(value, label=label, max_length=254)
        if not cleaned:
            return ""
        try:
            validate_email(cleaned)
        except ValidationError:
            raise HttpError(400, f"{label} 형식이 올바르지 않습니다.") from None
        return cleaned

    return _clean


def clean_phone(value: str) -> str:
    cleaned = _clean_text(value, label="전화번호", max_length=20)
    if not cleaned:
        return ""
    digit_count = sum(char.isdigit() for char in cleaned)
    if not PHONE_PATTERN.match(cleaned) or not 8 <= digit_count <= 15:
        raise HttpError(400, "전화번호는 숫자와 -, +, 괄호로 8~15자리를 입력해 주세요.")
    return cleaned


def _text_cleaner(label: str, max_length: int | None) -> Callable[[str], str]:
    def _clean(value: str) -> str:
        return _clean_text(value, label=label, max_length=max_length)

    return _clean


CLEANERS: dict[str, Callable[[str], str]] = {
    "business_number": clean_business_number,
    "representative_name": _text_cleaner("대표자명", 50),
    "address": _text_cleaner("주소", 255),
    "business_type": _text_cleaner("업태", 100),
    "business_item": _text_cleaner("종목", 100),
    "representative_email": _email_cleaner("대표 이메일"),
    "manager_email": _email_cleaner("담당자 이메일"),
    "phone": clean_phone,
    "memo": _text_cleaner("비고", None),
}


def apply_workspace_info(workspace: Workspace, data: dict[str, Any]) -> None:
    """보낸 기본정보 칸만 검증해 workspace에 넣습니다. null은 빈 값으로 비웁니다."""
    for field in WORKSPACE_INFO_FIELDS:
        if field not in data:
            continue
        value = data[field]
        setattr(workspace, field, CLEANERS[field]("" if value is None else str(value)))
