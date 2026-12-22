"""발송 첨부를 확인하고 실제 파일로 바꿉니다.

첨부는 네 곳에서 옵니다.
- mail: 내 메일함에 있는 메일의 첨부(uid, folder, part_id)
- document: 회사 문서함 파일(workspace_id, file_id)
- upload: 메일 업로드 링크로 PC에서 올린 임시 파일(upload_key 또는 upload_id). 문서함에는 없습니다.
- 화면에서 직접 올린 파일
"""

from __future__ import annotations

import logging
import mimetypes
import os
import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from typing import Any

from django.db import DatabaseError, transaction
from django.utils import timezone
from ninja import UploadedFile
from ninja.errors import HttpError

from document.models import DocumentFile, DocumentMailLog
from document.storage import download_to_temp
from document.utils import get_visible_file
from mail.models import MailUpload

logger = logging.getLogger(__name__)

MAX_ATTACHMENTS = 20
MAX_TOTAL_BYTES = 25 * 1024 * 1024
DEFAULT_MIME = "application/octet-stream"

_MIME = re.compile(r"^[a-z0-9][a-z0-9!#$&^_.+-]*/[a-z0-9][a-z0-9!#$&^_.+-]*$")
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")

OutgoingFile = tuple[str, bytes, str]
# (uid, folder, part_id 목록) -> 같은 순서의 (파일명, Content-Type, 바이트)
MailFetcher = Callable[[str, str, list[str]], list[tuple[str, str, bytes]]]


@dataclass
class ResolvedAttachments:
    files: list[OutgoingFile] = field(default_factory=list)
    documents: list[DocumentFile] = field(default_factory=list)
    uploads: list[MailUpload] = field(default_factory=list)


def clean_filename(name: str | None) -> str:
    base = os.path.basename(_CONTROL.sub("", name or "").replace("\\", "/")).strip()
    return base[:255] or "attachment"


def clean_mime(value: str | None, filename: str) -> str:
    """메일 머리글에 넣을 수 있는 형식만 남깁니다. 모르면 파일 이름으로 정합니다."""
    cleaned = (value or "").split(";", 1)[0].strip().lower()
    if not _MIME.match(cleaned):
        cleaned = mimetypes.guess_type(filename)[0] or DEFAULT_MIME
    if cleaned.startswith(("multipart/", "message/")):
        # 전달된 메일(.eml)을 base64로 실으면 규격에 어긋나므로 일반 파일로 붙입니다.
        return DEFAULT_MIME
    return cleaned


def limits() -> dict[str, int]:
    """화면 안내에 쓰는 첨부 한도입니다."""
    return {"max_count": MAX_ATTACHMENTS, "max_total_bytes": MAX_TOTAL_BYTES}


def assert_limits(count: int, total: int) -> None:
    if count > MAX_ATTACHMENTS:
        raise HttpError(400, f"첨부는 {MAX_ATTACHMENTS}개까지 보낼 수 있습니다.")
    if total > MAX_TOTAL_BYTES:
        limit = MAX_TOTAL_BYTES // (1024 * 1024)
        raise HttpError(400, f"첨부는 모두 합쳐 {limit}MB까지 보낼 수 있습니다.")


def read_uploads(uploads: Iterable[UploadedFile]) -> list[OutgoingFile]:
    """올린 파일을 읽습니다. 한도를 넘으면 내용을 읽기 전에 막습니다."""
    items = list(uploads)
    assert_limits(len(items), sum(item.size or 0 for item in items))
    files: list[OutgoingFile] = []
    for item in items:
        filename = clean_filename(item.name)
        files.append((filename, item.read(), clean_mime(item.content_type, filename)))
    return files


def normalize_refs(refs: Iterable[dict[str, Any]] | None) -> list[dict[str, Any]]:
    """첨부 지정 값을 확인하고 쓰는 값만 남깁니다. 같은 첨부는 한 번만 둡니다."""
    cleaned: list[dict[str, Any]] = []
    for ref in refs or []:
        if not isinstance(ref, dict):
            raise HttpError(400, "첨부 형식이 올바르지 않습니다.")
        source = ref.get("source")
        if source == "mail":
            uid = str(ref.get("uid") or "").strip()
            part_id = str(ref.get("part_id") or "").strip()
            if not uid or not part_id:
                raise HttpError(400, "메일 첨부는 uid와 part_id가 필요합니다.")
            folder = str(ref.get("folder") or "").strip() or "INBOX"
            item = {"source": "mail", "uid": uid, "folder": folder, "part_id": part_id}
        elif source == "document":
            try:
                item = {
                    "source": "document",
                    "workspace_id": int(ref["workspace_id"]),
                    "file_id": int(ref["file_id"]),
                }
            except (KeyError, TypeError, ValueError):
                raise HttpError(400, "문서 첨부는 workspace_id와 file_id가 필요합니다.") from None
        elif source == "upload":
            item = _upload_ref(ref)
        else:
            raise HttpError(400, "첨부 source는 mail, document, upload 중 하나입니다.")
        if item not in cleaned:
            cleaned.append(item)
    assert_limits(len(cleaned), 0)
    return cleaned


def _upload_ref(ref: dict[str, Any]) -> dict[str, Any]:
    upload_key = str(ref.get("upload_key") or "").strip()
    raw_id = ref.get("upload_id")
    try:
        upload_id = None if raw_id in (None, "") else int(raw_id)
    except (TypeError, ValueError):
        raise HttpError(400, "upload_id가 올바르지 않습니다.") from None
    if not upload_key and upload_id is None:
        raise HttpError(400, "PC 파일 첨부는 upload_key나 upload_id가 필요합니다.")
    return {"source": "upload", "upload_key": upload_key, "upload_id": upload_id}


def _uploads(user, refs: list[dict[str, Any]]) -> dict[int, list[MailUpload]]:
    """내가 올린 파일 중 아직 붙일 수 있는 것만 가져옵니다. 같은 파일은 처음 지정한 자리에 한 번만 둡니다."""
    found: dict[int, list[MailUpload]] = {}
    seen: set[int] = set()
    for index, ref in enumerate(refs):
        if ref["source"] != "upload":
            continue
        rows = MailUpload.objects.filter(user=user, expires_at__gt=timezone.now())
        if ref["upload_id"] is not None:
            rows = rows.filter(id=ref["upload_id"])
        if ref["upload_key"]:
            rows = rows.filter(upload_key=ref["upload_key"])
        items = list(rows.order_by("id"))
        if not items:
            raise HttpError(404, "올린 파일을 찾을 수 없습니다. 올린 지 하루가 지났으면 다시 올려 주세요.")
        found[index] = [item for item in items if item.id not in seen]
        seen.update(item.id for item in items)
    return found


def _documents(user, refs: list[dict[str, Any]]) -> dict[int, DocumentFile]:
    """볼 수 있는 문서만 가져옵니다. 남의 개인 문서는 404입니다."""
    return {
        index: get_visible_file(user, ref["workspace_id"], ref["file_id"])
        for index, ref in enumerate(refs)
        if ref["source"] == "document"
    }


def _mail_groups(refs: list[dict[str, Any]]) -> dict[tuple[str, str], list[int]]:
    groups: dict[tuple[str, str], list[int]] = {}
    for index, ref in enumerate(refs):
        if ref["source"] == "mail":
            groups.setdefault((ref["uid"], ref["folder"]), []).append(index)
    return groups


def _read_document(file: DocumentFile) -> bytes:
    try:
        path = download_to_temp(file.object_key, "")
    except HttpError:
        raise
    except Exception as exc:
        logger.warning("mail attachment download failed file_id=%s", file.id, exc_info=True)
        raise HttpError(502, "문서 파일을 가져오지 못했습니다.") from exc
    try:
        with open(path, "rb") as handle:
            return handle.read()
    finally:
        os.remove(path)


def _read_upload(upload: MailUpload) -> bytes:
    try:
        path = download_to_temp(upload.object_key, "")
    except HttpError:
        raise
    except Exception as exc:
        logger.warning("mail upload download failed upload_id=%s", upload.id, exc_info=True)
        raise HttpError(502, "올린 파일을 가져오지 못했습니다.") from exc
    try:
        with open(path, "rb") as handle:
            return handle.read()
    finally:
        os.remove(path)


def resolve(
    user,
    refs: Iterable[dict[str, Any]] | None,
    fetch_mail: MailFetcher,
    *,
    extra: Iterable[OutgoingFile] = (),
) -> ResolvedAttachments:
    """지정한 첨부를 순서대로 내려받습니다. extra는 이미 바이트가 있는 파일이고 맨 앞에 둡니다."""
    items = normalize_refs(refs)
    ready = list(extra)
    total = sum(len(content) for _name, content, _mime in ready)
    documents = _documents(user, items)
    uploads = _uploads(user, items)
    # upload_key 하나는 그 링크로 올린 파일 여러 개입니다.
    count = len(ready) + len(items) - len(uploads) + sum(len(rows) for rows in uploads.values())
    stored = sum(file.size for file in documents.values()) + sum(
        row.size for rows in uploads.values() for row in rows
    )
    assert_limits(count, total + stored)

    found: dict[int, list[OutgoingFile]] = {}
    for (uid, folder), indexes in _mail_groups(items).items():
        parts = fetch_mail(uid, folder, [items[index]["part_id"] for index in indexes])
        for index, (name, mime, content) in zip(indexes, parts, strict=True):
            filename = clean_filename(name)
            found[index] = [(filename, content, clean_mime(mime, filename))]
            total += len(content)
    assert_limits(count, total + stored)
    for index, file in documents.items():
        filename = clean_filename(file.original_filename)
        content = _read_document(file)
        found[index] = [(filename, content, clean_mime(file.content_type, filename))]
        total += len(content)
    for index, rows in uploads.items():
        found[index] = []
        for row in rows:
            content = _read_upload(row)
            found[index].append((row.filename, content, clean_mime(row.content_type, row.filename)))
            total += len(content)
    # 문서 size는 올린 쪽이 적은 값이라 실제 바이트로 한 번 더 봅니다.
    assert_limits(count, total)
    return ResolvedAttachments(
        files=[*ready, *(file for index in range(len(items)) for file in found[index])],
        documents=list(documents.values()),
        uploads=[row for rows in uploads.values() for row in rows],
    )


def describe(
    user,
    refs: Iterable[dict[str, Any]] | None,
    load_message: Callable[[str, str], dict[str, Any]],
) -> list[dict[str, Any]]:
    """발송 초안에 보여 줄 파일 이름과 크기를 붙입니다. 문서 내용은 내려받지 않습니다."""
    items = normalize_refs(refs)
    documents = _documents(user, items)
    described: dict[int, list[dict[str, Any]]] = {}
    for index, file in documents.items():
        described[index] = [
            {
                **items[index],
                "filename": clean_filename(file.original_filename),
                "content_type": file.content_type,
                "size": file.size,
            }
        ]
    for index, rows in _uploads(user, items).items():
        # 링크 하나로 올린 파일도 하나씩 적어 두어야 확인할 때 무엇이 붙는지 보입니다.
        described[index] = [
            {
                "source": "upload",
                "upload_key": row.upload_key,
                "upload_id": row.id,
                "filename": row.filename,
                "content_type": row.content_type,
                "size": row.size,
            }
            for row in rows
        ]
    for (uid, folder), indexes in _mail_groups(items).items():
        parts = {part["part_id"]: part for part in load_message(uid, folder)["attachments"]}
        for index in indexes:
            part = parts.get(items[index]["part_id"])
            if part is None:
                raise HttpError(404, "첨부를 찾을 수 없습니다.")
            described[index] = [
                {
                    **items[index],
                    "filename": clean_filename(part["filename"]),
                    "content_type": part["content_type"],
                    "size": part["size"],
                }
            ]
    result = [item for index in range(len(items)) for item in described[index]]
    assert_limits(len(result), sum(item["size"] for item in result))
    return result


def log_documents(
    user,
    documents: list[DocumentFile],
    *,
    recipients: list[str],
    subject: str,
    error: str = "",
) -> None:
    """문서마다 발송 이력을 남깁니다. 이력 저장이 실패해도 이미 나간 메일을 실패로 만들지 않습니다."""
    if not documents:
        return
    failed = bool(error)
    try:
        with transaction.atomic():
            DocumentMailLog.objects.bulk_create(
                DocumentMailLog(
                    file=file,
                    sender=user,
                    recipients=recipients,
                    subject=subject[:300],
                    status=DocumentMailLog.Status.FAILED if failed else DocumentMailLog.Status.SENT,
                    sent_at=None if failed else timezone.now(),
                    error=error,
                )
                for file in documents
            )
    except DatabaseError:
        logger.exception("document mail log failed")
