"""ChatGPT·Claude 대화에 보여 줄 메일 첨부 다운로드 링크입니다.

MCP 응답에는 파일 바이트를 싣지 않고 짧은 서버 주소를 줍니다. 파일은 저장소에 두지 않고, 링크를 여는 순간
본인 메일함에서 다시 가져옵니다.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any
from urllib.parse import quote

from django.conf import settings
from django.core import signing
from django.urls import reverse

from document.names import sanitize_windows_name
from document.uploads import LINK_EXPIRES, active_link_user, load_link_token
from mail import service
from mail.attachments import clean_filename, clean_mime

_LINK_SALT = "mail.attachment-link"
# 파일 이름은 보낸 사람이 정합니다. 저장 명령을 깨는 따옴표·셸 문자와 확장자를 속이는 방향 제어 문자를 바꿉니다.
_UNSAFE_NAME = re.compile("['`$\u2018-\u201f\u200e\u200f\u202a-\u202e\u2066-\u2069]")


@dataclass(frozen=True)
class AttachmentFile:
    filename: str
    content_type: str
    content: bytes


def content_disposition(filename: str) -> str:
    """한글 파일명이 깨지지 않게 RFC 5987 filename*와 ASCII 대체 이름을 함께 씁니다."""
    safe = re.sub(r"[\"\\\r\n]", "", filename).strip() or "attachment"
    fallback = re.sub(r"[^\x20-\x7e]", "_", safe)
    return f"attachment; filename=\"{fallback}\"; filename*=UTF-8''{quote(safe, safe='')}"


def _save_name(name: str) -> str:
    cleaned = _UNSAFE_NAME.sub("_", clean_filename(name)).lstrip(". ")
    return sanitize_windows_name(cleaned, fallback="attachment")


def _load(user: Any, uid: str, part_id: str, folder: str) -> AttachmentFile:
    name, content_type, content = service.get_attachment(user, uid, part_id, folder=folder)
    filename = _save_name(name)
    return AttachmentFile(filename, clean_mime(content_type, filename), content)


def create_attachment_link(user: Any, uid: str, part_id: str, folder: str) -> dict[str, Any]:
    """없는 첨부의 링크를 주지 않도록 파일을 한 번 가져와 확인하고, 이름과 크기를 함께 돌려줍니다."""
    folder_name = (folder or "").strip() or "INBOX"
    file = _load(user, uid, part_id, folder_name)
    token = signing.dumps(
        {"user": user.id, "uid": uid, "part": part_id, "folder": folder_name}, salt=_LINK_SALT
    )
    # 콜론은 주소를 옮기는 앱이 %3A로 바꿀 수 있어 점으로 씁니다. 서명 토큰에는 점이 없습니다.
    path = reverse("mail-attachment", args=[token.replace(":", ".")])
    return {
        "url": f"{settings.BASE_URL.rstrip('/')}{path}",
        "expires_in": LINK_EXPIRES,
        "filename": file.filename,
        "content_type": file.content_type,
        "size": len(file.content),
    }


def open_attachment_link(token: str) -> AttachmentFile:
    """링크를 열 때마다 계정 상태를 다시 확인하고 본인 메일함에서 파일을 가져옵니다."""
    data = load_link_token(token.replace(".", ":"), _LINK_SALT, LINK_EXPIRES)
    user = active_link_user(data["user"])
    return _load(user, data["uid"], data["part"], data["folder"])
