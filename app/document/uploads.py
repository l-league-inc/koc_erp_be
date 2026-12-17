"""ChatGPT·Claude에서 미디어(문서함)로 파일을 올리는 방법입니다.

- 업로드 링크: 로그인 없이 브라우저로 여는 짧은 주소입니다. 같은 문서함의 폴더를 골라 올리는 것만 됩니다.
- 바로 올리기: Claude가 작업 공간에서 만든 파일을 같은 링크의 direct_url로 한 번에 보내 저장합니다.
- 대화 파일: 첨부했거나 ChatGPT가 만든 파일을 ChatGPT가 넘긴 임시 주소에서 서버가 내려받아 저장합니다.
- 텍스트: 대화에서 쓴 내용을 그대로 파일로 저장합니다.
"""

import hashlib
import logging
import mimetypes
import os
import tempfile
import time
import unicodedata
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

import httpx
from django.conf import settings
from django.contrib.auth import get_user_model
from django.core import signing
from django.core.files.uploadedfile import TemporaryUploadedFile, UploadedFile
from django.urls import reverse
from ninja.errors import HttpError

from document.models import DocumentFile, DocumentFolder, DocumentSpace
from document.names import allocate_unique_name
from document.storage import (
    MAX_TRANSFER_EXPIRES,
    assert_uploaded,
    build_object_key,
    clean_content_type,
    display_filename,
    upload_bytes,
    upload_from_path,
)
from document.utils import create_file, create_upload, find_folder, folder_path, list_folders

logger = logging.getLogger("document")
User = get_user_model()

LINK_EXPIRES = 30 * 60
# 1GB를 올리는 동안 링크가 끝나도 이미 시작한 파일은 등록되게 합니다.
TICKET_EXPIRES = MAX_TRANSFER_EXPIRES + 10 * 60
_LINK_SALT = "document.upload-link"
_TICKET_SALT = "document.upload-ticket"

MAX_ATTACHMENTS = 10
MAX_ATTACHMENT_BYTES = 100 * 1024 * 1024
# MCP 호출 제한(120초) 안에 끝나게 합니다.
ATTACHMENT_DEADLINE_SECONDS = 100.0
_CHUNK_BYTES = 1024 * 1024
MAX_TEXT_BYTES = 1024 * 1024
TEXT_CONTENT_TYPES = {
    ".txt": "text/plain",
    ".md": "text/markdown",
    ".csv": "text/csv",
    ".tsv": "text/tab-separated-values",
    ".json": "application/json",
}
# 서버 이미지의 mimetypes는 Office 형식을 모릅니다.
_OFFICE_CONTENT_TYPES = {
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    ".pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
}
_UNKNOWN_CONTENT_TYPE = "application/octet-stream"
# BOM이 없으면 Excel이 한글을 깨뜨립니다.
_EXCEL_EXTENSIONS = {".csv", ".tsv"}

_SPACE_LABELS = {
    DocumentSpace.Kind.SHARED: "공유 문서함",
    DocumentSpace.Kind.PERSONAL: "내 문서함",
}


@dataclass(frozen=True)
class UploadLink:
    user: Any
    workspace_id: int
    folder: DocumentFolder


def folder_label(folder: DocumentFolder) -> str:
    label = _SPACE_LABELS[folder.space.kind]
    path = folder_path(folder)
    return f"{label}/{path}" if path else label


def create_upload_link(user, workspace_id: int, folder_id: int | None, space_kind: str) -> dict:
    folder = find_folder(user, workspace_id, folder_id, space_kind)
    token = signing.dumps(
        {"user": user.id, "workspace": workspace_id, "folder": folder.id},
        salt=_LINK_SALT,
    )
    base_url = settings.BASE_URL.rstrip("/")
    return {
        "url": f"{base_url}{reverse('media-upload', args=[token])}",
        "direct_url": f"{base_url}/api/v1/document-link/{token}/file",
        "expires_in": LINK_EXPIRES,
        "folder_id": folder.id,
        "space_kind": folder.space.kind,
        "location": folder_label(folder),
    }


def open_upload_link(token: str) -> UploadLink:
    """링크를 열 때마다 계정 상태, 멤버 여부, 폴더 권한을 다시 확인합니다."""
    data = load_link_token(token, _LINK_SALT, LINK_EXPIRES)
    user = active_link_user(data["user"])
    folder = find_folder(user, data["workspace"], data["folder"], "")
    return UploadLink(user=user, workspace_id=data["workspace"], folder=folder)


def _link_folder(link: UploadLink, folder_id: int | None) -> DocumentFolder:
    """링크를 만든 문서함 밖은 고를 수 없습니다. 공유 링크로 개인 폴더가 보이면 안 됩니다."""
    if folder_id is None:
        return link.folder
    folder = find_folder(link.user, link.workspace_id, folder_id, "")
    if folder.space_id != link.folder.space_id:
        raise HttpError(404, "폴더를 찾을 수 없습니다.")
    return folder


def browse_link_folder(token: str, folder_id: int | None) -> dict:
    """업로드 페이지에서 저장할 폴더를 한 단계씩 고를 때 씁니다. 파일은 보여 주지 않습니다."""
    link = open_upload_link(token)
    folder = _link_folder(link, folder_id)
    children = list_folders(link.user, link.workspace_id, folder.space_id, folder.id)
    return {
        "id": folder.id,
        "parent_id": folder.parent_id,
        "location": folder_label(folder),
        "folders": [{"id": child["id"], "name": child["name"]} for child in children],
    }


def create_link_ticket(
    token: str, file_name: str, content_type: str, size: int, folder_id: int | None = None
) -> dict:
    link = open_upload_link(token)
    folder = _link_folder(link, folder_id)
    filename = _filename(file_name)
    upload = create_upload(
        link.user,
        link.workspace_id,
        folder.id,
        filename,
        _content_type(content_type, filename),
        size,
    )
    ticket = signing.dumps(
        {
            "user": link.user.id,
            "workspace": link.workspace_id,
            "folder": folder.id,
            "object_key": upload["object_key"],
            "filename": filename,
            "content_type": upload["content_type"],
            "size": size,
        },
        salt=_TICKET_SALT,
    )
    return {
        "upload_url": upload["upload_url"],
        "content_type": upload["content_type"],
        "expires_in": upload["expires_in"],
        "estimated_seconds": upload["estimated_seconds"],
        "ticket": ticket,
    }


def complete_link_upload(ticket: str) -> dict:
    data = load_link_token(ticket, _TICKET_SALT, TICKET_EXPIRES)
    user = active_link_user(data["user"])
    folder = find_folder(user, data["workspace"], data["folder"], "")
    assert_uploaded(data["workspace"], data["object_key"], data["size"])
    return _register(
        user,
        data["workspace"],
        folder,
        object_key=data["object_key"],
        filename=data["filename"],
        content_type=data["content_type"],
        size=data["size"],
    )


def save_link_file(token: str, upload: UploadedFile) -> dict:
    """AI가 작업 공간에 만든 파일을 요청 한 번으로 저장하고 등록합니다."""
    link = open_upload_link(token)
    filename = _filename(upload.name or "")
    size = upload.size or 0
    if size == 0:
        raise HttpError(400, "빈 파일은 저장할 수 없습니다.")
    if size > MAX_ATTACHMENT_BYTES:
        raise HttpError(400, "바로 올리기는 100MB까지입니다. 큰 파일은 업로드 링크로 올립니다.")
    content_type = _content_type(upload.content_type or "", filename)
    digest = hashlib.sha256()
    for chunk in upload.chunks(_CHUNK_BYTES):
        digest.update(chunk)
    object_key = build_object_key(link.workspace_id, filename)
    if isinstance(upload, TemporaryUploadedFile):
        upload_from_path(upload.temporary_file_path(), object_key, content_type)
    else:
        upload.seek(0)
        upload_bytes(upload.read(), object_key, content_type)
    saved = _register(
        link.user,
        link.workspace_id,
        link.folder,
        object_key=object_key,
        filename=filename,
        content_type=content_type,
        size=size,
        content_hash=digest.hexdigest(),
    )
    return _with_location(saved, link.folder)


def register_uploaded_file(user, workspace_id: int, data: dict) -> dict:
    """AI가 PUT을 빠뜨리고 등록하면 빈 문서가 남으므로, 저장소에 파일이 있는지 먼저 봅니다."""
    find_folder(user, workspace_id, int(data["folder_id"]), "")
    assert_uploaded(workspace_id, str(data["object_key"]), int(data["size"]))
    return create_file(user, workspace_id, data)


def save_attachments(
    user,
    workspace_id: int,
    files: list[dict],
    folder_id: int | None,
    space_kind: str,
) -> dict:
    """한 파일이 실패해도 나머지는 저장하고, 실패한 이유를 파일마다 돌려줍니다."""
    if not files:
        raise HttpError(400, "저장할 첨부 파일이 필요합니다.")
    if len(files) > MAX_ATTACHMENTS:
        raise HttpError(400, f"한 번에 {MAX_ATTACHMENTS}개까지 저장할 수 있습니다.")
    folder = find_folder(user, workspace_id, folder_id, space_kind)
    deadline = time.monotonic() + ATTACHMENT_DEADLINE_SECONDS
    saved: list[dict] = []
    failed: list[dict] = []
    for index, item in enumerate(files, start=1):
        name = item.get("file_name") or _fallback_name(index, item.get("mime_type") or "")
        try:
            saved.append(_save_attachment(user, workspace_id, folder, item, name, deadline))
        except HttpError as exc:
            failed.append({"file_name": name, "detail": str(exc)})
    return {
        "location": folder_label(folder),
        "folder_id": folder.id,
        "space_kind": folder.space.kind,
        "saved": saved,
        "failed": failed,
    }


def save_text(
    user,
    workspace_id: int,
    file_name: str,
    content: str,
    folder_id: int | None,
    space_kind: str,
) -> dict:
    folder = find_folder(user, workspace_id, folder_id, space_kind)
    filename = _filename(file_name)
    extension = os.path.splitext(filename)[1].lower()
    content_type = TEXT_CONTENT_TYPES.get(extension)
    if content_type is None:
        raise HttpError(400, "txt, md, csv, tsv, json 파일만 바로 저장할 수 있습니다.")
    if not content.strip():
        raise HttpError(400, "빈 파일은 저장할 수 없습니다.")
    try:
        body = content.encode("utf-8-sig" if extension in _EXCEL_EXTENSIONS else "utf-8")
    except UnicodeEncodeError:
        raise HttpError(400, "저장할 수 없는 문자가 있습니다.") from None
    if len(body) > MAX_TEXT_BYTES:
        raise HttpError(400, "바로 저장은 1MB까지입니다. 큰 파일은 업로드 링크로 올립니다.")
    object_key = build_object_key(workspace_id, filename)
    upload_bytes(body, object_key, content_type)
    saved = _register(
        user,
        workspace_id,
        folder,
        object_key=object_key,
        filename=filename,
        content_type=content_type,
        size=len(body),
        content_hash=hashlib.sha256(body).hexdigest(),
    )
    return _with_location(saved, folder)


def _save_attachment(
    user,
    workspace_id: int,
    folder: DocumentFolder,
    item: dict,
    name: str,
    deadline: float,
) -> dict:
    filename = _filename(name)
    content_type = _content_type(item.get("mime_type") or "", filename)
    path, size, digest = _download_attachment(item["download_url"], deadline)
    try:
        object_key = build_object_key(workspace_id, filename)
        upload_from_path(path, object_key, content_type)
    finally:
        os.remove(path)
    return _register(
        user,
        workspace_id,
        folder,
        object_key=object_key,
        filename=filename,
        content_type=content_type,
        size=size,
        content_hash=digest,
    )


def is_attachment_url(url: str) -> bool:
    """서버가 내부망이나 임의 주소를 열지 않게 정해 둔 호스트의 https만 받습니다."""
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError:
        return False
    host = (parts.hostname or "").lower()
    if parts.scheme != "https" or port not in {None, 443} or parts.username or parts.password:
        return False
    return any(
        host == allowed or host.endswith(f".{allowed}")
        for allowed in settings.MCP_ATTACHMENT_HOSTS
    )


def _download_attachment(url: str, deadline: float) -> tuple[str, int, str]:
    if not is_attachment_url(url):
        logger.warning("media attachment host rejected: %s", _host_of(url))
        raise HttpError(
            400,
            "대화에 첨부했거나 대화에서 만든 파일만 저장할 수 있습니다. 다른 파일은 업로드 링크로 올립니다.",
        )
    digest = hashlib.sha256()
    size = 0
    handle = tempfile.NamedTemporaryFile(delete=False)
    try:
        with handle, httpx.stream("GET", url, timeout=20.0, follow_redirects=False) as response:
            if response.status_code != 200:
                raise HttpError(502, "파일을 받지 못했습니다. 파일을 다시 첨부하거나 만들어 주세요.")
            for chunk in response.iter_bytes(_CHUNK_BYTES):
                size += len(chunk)
                if size > MAX_ATTACHMENT_BYTES:
                    raise HttpError(400, "첨부는 100MB까지입니다. 큰 파일은 업로드 링크로 올립니다.")
                if time.monotonic() > deadline:
                    raise HttpError(504, "시간이 오래 걸려 멈췄습니다. 업로드 링크로 올립니다.")
                digest.update(chunk)
                handle.write(chunk)
        if size == 0:
            raise HttpError(400, "빈 파일은 저장할 수 없습니다.")
    except httpx.HTTPError:
        os.remove(handle.name)
        raise HttpError(502, "파일을 받지 못했습니다. 파일을 다시 첨부하거나 만들어 주세요.") from None
    except Exception:
        os.remove(handle.name)
        raise
    return handle.name, size, digest.hexdigest()


def _register(
    user,
    workspace_id: int,
    folder: DocumentFolder,
    *,
    object_key: str,
    filename: str,
    content_type: str,
    size: int,
    content_hash: str = "",
) -> dict:
    """같은 이름이 있으면 덮어쓰지 않고 `이름 (2).확장자`로 저장합니다."""
    taken = set(
        DocumentFile.objects.filter(folder=folder).values_list("original_filename", flat=True)
    )
    created = create_file(
        user,
        workspace_id,
        {
            "folder_id": folder.id,
            "object_key": object_key,
            "original_filename": allocate_unique_name(filename, taken, fallback="file"),
            "content_type": content_type,
            "size": size,
            "content_hash": content_hash,
        },
    )
    return {
        "id": created["id"],
        "original_filename": created["original_filename"],
        "path": created["path"],
        "size": created["size"],
        "content_type": created["content_type"],
        "index_status": created["index_status"],
    }


def _with_location(saved: dict, folder: DocumentFolder) -> dict:
    return {
        **saved,
        "location": folder_label(folder),
        "folder_id": folder.id,
        "space_kind": folder.space.kind,
    }


def load_link_token(token: str, salt: str, max_age: int) -> dict:
    try:
        return signing.loads(token, salt=salt, max_age=max_age)
    except signing.SignatureExpired:
        raise HttpError(410, "링크가 만료되었습니다. 대화에서 새 링크를 받아 주세요.") from None
    except signing.BadSignature:
        raise HttpError(400, "링크가 올바르지 않습니다.") from None


def active_link_user(user_id: int):
    user = User.objects.filter(id=user_id).first()
    blocked = {User.UserStatusChoice.WITHDRAW, User.UserStatusChoice.SUSPENDED}
    if user is None or not user.is_active or user.status in blocked:
        raise HttpError(403, "사용할 수 없는 계정입니다.")
    return user


def _filename(value: str) -> str:
    """맥에서 올린 한글 이름은 자모가 풀려 있어 합칩니다."""
    return display_filename(unicodedata.normalize("NFC", value or ""))


def _content_type(value: str, filename: str) -> str:
    """curl처럼 형식을 모른다고 보내면 확장자로 다시 정합니다."""
    cleaned = clean_content_type(value)
    if cleaned != _UNKNOWN_CONTENT_TYPE:
        return cleaned
    extension = os.path.splitext(filename)[1].lower()
    known = {**TEXT_CONTENT_TYPES, **_OFFICE_CONTENT_TYPES}.get(extension)
    return known or clean_content_type(mimetypes.guess_type(filename)[0] or "")


def _fallback_name(index: int, mime_type: str) -> str:
    extension = mimetypes.guess_extension(mime_type.split(";", 1)[0].strip()) or ""
    return f"첨부 {index}{extension}"


def _host_of(url: str) -> str:
    try:
        return urlsplit(url).hostname or "-"
    except ValueError:
        return "-"
