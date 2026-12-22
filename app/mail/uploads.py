"""메일에 붙일 PC 파일을 문서함에 넣지 않고 잠시 받아 두는 곳입니다.

- 업로드 링크: 로그인 없이 브라우저로 여는 짧은 주소에서 PC 파일을 고릅니다.
- 바로 올리기: Claude가 사용자 컴퓨터에서 읽을 수 있는 파일을 같은 링크의 direct_url로 보냅니다.
- 발송: 메일 발송 attachments에 {"source": "upload", "upload_key": ...}로 붙입니다.
- 올린 파일은 하루 동안만 붙일 수 있고, 그 뒤에는 저장소와 기록을 함께 지웁니다.
"""

from __future__ import annotations

import logging
import secrets
import unicodedata
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core import signing
from django.core.files.uploadedfile import TemporaryUploadedFile, UploadedFile
from django.db import transaction
from django.db.models import Sum
from django.urls import reverse
from django.utils import timezone
from ninja.errors import HttpError

from document.storage import delete_object, upload_bytes, upload_from_path
from document.uploads import active_link_user, load_link_token
from mail.attachments import assert_limits, clean_filename, clean_mime, limits
from mail.models import MailUpload

logger = logging.getLogger(__name__)
User = get_user_model()

LINK_EXPIRES = 30 * 60
KEEP_FOR = timedelta(hours=24)
_LINK_SALT = "mail.upload-link"
_PURGE_BATCH = 200


@dataclass(frozen=True)
class UploadLink:
    user: Any
    upload_key: str


def _prefix(user_id: int, upload_key: str) -> str:
    return f"{settings.SERVICE_NAME.lower()}/mail-uploads/{settings.DJANGO_ENV_NAME}/{user_id}/{upload_key}/"


def serialize_upload(upload: MailUpload) -> dict[str, Any]:
    return {
        "id": upload.id,
        "upload_key": upload.upload_key,
        "filename": upload.filename,
        "content_type": upload.content_type,
        "size": upload.size,
        "created_at": upload.created_at,
        "expires_at": upload.expires_at,
    }


def create_upload_link(user) -> dict[str, Any]:
    """메일 첨부용 업로드 링크입니다. 링크마다 upload_key가 새로 생기고, 그 키로 올린 파일을 한 번에 붙입니다."""
    purge_expired()
    upload_key = secrets.token_urlsafe(12)
    token = signing.dumps({"user": user.id, "key": upload_key}, salt=_LINK_SALT)
    base_url = settings.BASE_URL.rstrip("/")
    return {
        "upload_key": upload_key,
        "url": f"{base_url}{reverse('mail-upload', args=[token])}",
        "direct_url": f"{base_url}/api/v1/mail-link/{token}/file",
        "expires_in": LINK_EXPIRES,
        "keep_seconds": int(KEEP_FOR.total_seconds()),
        **limits(),
    }


def open_upload_link(token: str) -> UploadLink:
    """링크를 열 때마다 계정 상태를 다시 확인합니다. 퇴사·정지된 계정의 링크는 쓸 수 없습니다."""
    data = load_link_token(token, _LINK_SALT, LINK_EXPIRES)
    return UploadLink(user=active_link_user(data["user"]), upload_key=str(data["key"]))


def _live(user, upload_key: str):
    return MailUpload.objects.filter(user=user, upload_key=upload_key, expires_at__gt=timezone.now())


def list_uploads(user, upload_key: str) -> list[dict[str, Any]]:
    """그 링크로 올린 파일 중 아직 붙일 수 있는 것입니다. 남의 키를 넣으면 빈 목록입니다."""
    key = (upload_key or "").strip()
    if not key:
        raise HttpError(400, "upload_key가 필요합니다.")
    return [serialize_upload(row) for row in _live(user, key).order_by("id")]


def link_uploads(token: str) -> list[dict[str, Any]]:
    """업로드 페이지가 이미 올린 파일을 다시 보여 줄 때 씁니다."""
    link = open_upload_link(token)
    return [serialize_upload(row) for row in _live(link.user, link.upload_key).order_by("id")]


def _assert_room(link: UploadLink, size: int) -> None:
    rows = _live(link.user, link.upload_key)
    total = rows.aggregate(total=Sum("size"))["total"] or 0
    assert_limits(rows.count() + 1, total + size)


def save_link_file(token: str, upload: UploadedFile) -> dict[str, Any]:
    """링크로 받은 파일 하나를 비공개 저장소에 둡니다. 한 링크로 메일 한 통에 붙일 수 있는 만큼만 받습니다."""
    link = open_upload_link(token)
    filename = clean_filename(unicodedata.normalize("NFC", upload.name or ""))
    size = upload.size or 0
    if size <= 0:
        raise HttpError(400, "빈 파일은 붙일 수 없습니다.")
    _assert_room(link, size)
    content_type = clean_mime(upload.content_type, filename)
    object_key = f"{_prefix(link.user.id, link.upload_key)}{uuid.uuid4().hex}"
    if isinstance(upload, TemporaryUploadedFile):
        upload_from_path(upload.temporary_file_path(), object_key, content_type)
    else:
        upload.seek(0)
        upload_bytes(upload.read(), object_key, content_type)
    try:
        with transaction.atomic():
            # 같은 링크로 여러 파일을 한꺼번에 보내도 한도를 넘지 않게 올린 사람 단위로 차례를 정합니다.
            User.objects.select_for_update().filter(id=link.user.id).exists()
            _assert_room(link, size)
            row = MailUpload.objects.create(
                user=link.user,
                upload_key=link.upload_key,
                filename=filename,
                content_type=content_type,
                size=size,
                object_key=object_key,
                expires_at=timezone.now() + KEEP_FOR,
            )
    except Exception:
        _delete_quietly(object_key)
        raise
    return serialize_upload(row)


def _delete_quietly(object_key: str) -> bool:
    try:
        delete_object(object_key)
    except Exception:
        # 정리는 다음 링크를 만들 때 다시 합니다. 지우지 못했다고 업로드나 링크 만들기를 막지 않습니다.
        logger.warning("mail upload delete failed key=%s", object_key, exc_info=True)
        return False
    return True


def purge_expired(now: datetime | None = None, limit: int = _PURGE_BATCH) -> int:
    """기한이 지난 파일을 저장소와 기록에서 함께 지웁니다. 저장소에서 못 지운 것은 다음에 다시 시도합니다."""
    moment = now or timezone.now()
    rows = list(MailUpload.all_objects.filter(expires_at__lte=moment).order_by("id")[:limit])
    removed = [row.id for row in rows if _delete_quietly(row.object_key)]
    if removed:
        MailUpload.all_objects.filter(id__in=removed).delete()
    return len(removed)
