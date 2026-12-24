"""메일 계정·조회·발송 비즈니스 로직."""

from __future__ import annotations

from datetime import date
from typing import Any

from django.db import transaction
from django.utils import timezone
from ninja.errors import HttpError

from mail import attachments as outgoing
from mail import crypto, daum, representative
from mail.importance import LEVELS, normalize_levels
from mail.models import RepresentativeMailAccount, UserMailAccount
from mail.servers import MailServer, get_server


def _mask_username(username: str) -> str:
    text = (username or "").strip()
    if not text:
        return ""
    if "@" in text:
        local, _, domain = text.partition("@")
        if not local:
            return f"***@{domain}"
        if len(local) <= 2:
            return f"{local[0]}***@{domain}"
        return f"{local[:2]}***@{domain}"
    if len(text) <= 2:
        return f"{text[0]}***"
    return f"{text[:2]}***"


def serialize_account(account: UserMailAccount | None) -> dict[str, Any]:
    if account is None:
        return {
            "configured": False,
            "provider": UserMailAccount.Provider.DAUM,
            "username": "",
            "username_masked": "",
            "is_verified": False,
            "last_verified_at": None,
            "last_error": "",
            "notify_importances": list(LEVELS),
            "attachment_limits": outgoing.limits(),
        }
    return {
        "configured": True,
        "provider": account.provider,
        "username": account.username,
        "username_masked": _mask_username(account.username),
        "is_verified": account.is_verified,
        "last_verified_at": account.last_verified_at,
        "last_error": account.last_error or "",
        "notify_importances": normalize_levels(account.notify_importances),
        "attachment_limits": outgoing.limits(),
    }


def _account_response(user, account: UserMailAccount | None) -> dict[str, Any]:
    return {**serialize_account(account), "representatives": representative.available(user)}


def get_account(user) -> dict[str, Any]:
    account = UserMailAccount.objects.filter(user=user).first()
    return _account_response(user, account)


def _load_account(user) -> UserMailAccount:
    account = UserMailAccount.objects.filter(user=user).first()
    if account is None:
        raise HttpError(
            400,
            "메일 계정이 연결되어 있지 않습니다. 설정에서 Daum 또는 Naver 메일 아이디와 앱 비밀번호를 등록하세요.",
        )
    return account


def _credentials(account: UserMailAccount | RepresentativeMailAccount) -> tuple[str, str]:
    return account.username, crypto.decrypt_secret(account.password_encrypted)


def _clear_error(account: UserMailAccount | RepresentativeMailAccount) -> None:
    """같은 계정으로 다시 성공하면 지난 오류는 지웁니다. 남겨 두면 지금도 문제인 것처럼 보입니다."""
    if account.last_error:
        account.last_error = ""
        account.save(update_fields=["last_error", "updated_at"])


def _server_for(provider: str) -> MailServer:
    server = get_server(provider)
    if server is None:
        raise HttpError(400, "메일 제공자는 daum 또는 naver입니다.")
    return server


def verify_stored_account(account: UserMailAccount) -> None:
    """저장된 앱 비밀번호로 메일 연결을 확인하고 결과를 계정에 남깁니다."""
    try:
        username, password = _credentials(account)
        daum.test_connection(username, password, _server_for(account.provider))
    except HttpError as exc:
        account.is_verified = False
        account.last_error = str(exc.message)
        account.save(update_fields=["is_verified", "last_error", "updated_at"])
        raise
    account.is_verified = True
    account.last_verified_at = timezone.now()
    account.last_error = ""
    account.save(update_fields=["is_verified", "last_verified_at", "last_error", "updated_at"])


@transaction.atomic
def upsert_account(user, username: str, app_password: str, provider: str = "daum") -> dict[str, Any]:
    name = (username or "").strip()
    password = (app_password or "").strip()
    server = _server_for(provider)
    if not name:
        raise HttpError(400, "메일 아이디가 필요합니다.")
    if not password:
        raise HttpError(400, "앱 비밀번호가 필요합니다.")
    try:
        daum.test_connection(name, password, server)
    except HttpError as exc:
        account = UserMailAccount.objects.filter(user=user).first()
        if account is not None:
            account.last_error = str(exc.message)
            account.is_verified = False
            account.save(update_fields=["last_error", "is_verified", "updated_at"])
        raise
    encrypted = crypto.encrypt_secret(password)
    account = UserMailAccount.objects.filter(user=user).first()
    if account is None:
        deleted = UserMailAccount.all_objects.filter(user=user, deleted_at__isnull=False).first()
        if deleted is not None:
            deleted.restore()
            account = deleted
        else:
            account = UserMailAccount(user=user)
    if account.pk and (account.username != name or account.provider != server.provider):
        account.inbox_last_uid = None
        account.inbox_uidvalidity = None
    account.provider = server.provider
    account.username = name
    account.password_encrypted = encrypted
    account.is_verified = True
    account.last_verified_at = timezone.now()
    account.last_error = ""
    account.save()
    return _account_response(user, account)


@transaction.atomic
def update_notify_importances(user, importances: list[str]) -> dict[str, Any]:
    if not importances:
        raise HttpError(400, "수신 범위를 하나 이상 고르세요.")
    chosen: list[str] = []
    for item in importances:
        if item not in LEVELS:
            raise HttpError(400, "수신 범위는 urgent, normal, low만 쓸 수 있습니다.")
        if item not in chosen:
            chosen.append(item)
    account = _load_account(user)
    account.notify_importances = chosen
    account.save(update_fields=["notify_importances", "updated_at"])
    return _account_response(user, account)


@transaction.atomic
def delete_account(user) -> None:
    account = UserMailAccount.objects.filter(user=user).first()
    if account is None:
        raise HttpError(404, "메일 계정을 찾을 수 없습니다.")
    account.delete()


def list_messages(
    user,
    *,
    folder: str = "INBOX",
    limit: int = 20,
    unread_only: bool = False,
) -> list[dict[str, Any]]:
    account = _load_account(user)
    username, password = _credentials(account)
    server = _server_for(account.provider)
    folder_name = (folder or "INBOX").strip() or "INBOX"
    try:
        items = daum.list_messages(
            username,
            password,
            server,
            folder=folder_name,
            limit=limit,
            unread_only=unread_only,
        )
    except HttpError as exc:
        account.last_error = str(exc.message)
        account.save(update_fields=["last_error", "updated_at"])
        raise
    _clear_error(account)
    return items


def search_messages(
    user,
    *,
    folder: str = "INBOX",
    sender: str = "",
    subject: str = "",
    start_date: date | None = None,
    end_date: date | None = None,
    before_uid: int | None = None,
    limit: int = 20,
) -> dict[str, Any]:
    """보낸 사람·제목·기간으로 메일을 찾습니다. 조건은 하나 이상이고 모두 맞는 메일만 돌려줍니다."""
    sender_text = (sender or "").strip()
    subject_text = (subject or "").strip()
    if not (sender_text or subject_text or start_date or end_date):
        raise HttpError(400, "보낸 사람, 제목, 기간 중 하나는 필요합니다.")
    if start_date and end_date and start_date > end_date:
        raise HttpError(400, "시작일은 종료일보다 늦을 수 없습니다.")
    account = _load_account(user)
    username, password = _credentials(account)
    try:
        result = daum.search_messages(
            username,
            password,
            _server_for(account.provider),
            folder=(folder or "").strip() or "INBOX",
            sender=sender_text,
            subject=subject_text,
            start_date=start_date,
            end_date=end_date,
            before_uid=before_uid,
            limit=limit,
        )
    except HttpError as exc:
        account.last_error = str(exc.message)
        account.save(update_fields=["last_error", "updated_at"])
        raise
    _clear_error(account)
    return result


def list_folders(user) -> list[dict[str, Any]]:
    """메일함 폴더 목록입니다. 보낸편지함으로 쓰는 폴더는 role이 sent입니다."""
    account = _load_account(user)
    username, password = _credentials(account)
    try:
        folders = daum.list_folders(username, password, _server_for(account.provider))
    except HttpError as exc:
        account.last_error = str(exc.message)
        account.save(update_fields=["last_error", "updated_at"])
        raise
    _clear_error(account)
    return folders


def get_message(user, uid: str, *, folder: str = "INBOX") -> dict[str, Any]:
    account = _load_account(user)
    username, password = _credentials(account)
    server = _server_for(account.provider)
    folder_name = (folder or "INBOX").strip() or "INBOX"
    try:
        detail = daum.get_message(username, password, uid, server, folder=folder_name)
    except HttpError as exc:
        account.last_error = str(exc.message)
        account.save(update_fields=["last_error", "updated_at"])
        raise
    _clear_error(account)
    return detail


def get_attachment(
    user, uid: str, part_id: str, *, folder: str = "INBOX"
) -> tuple[str, str, bytes]:
    account = _load_account(user)
    username, password = _credentials(account)
    server = _server_for(account.provider)
    folder_name = (folder or "INBOX").strip() or "INBOX"
    try:
        return daum.get_attachment(username, password, uid, part_id, server, folder=folder_name)
    except HttpError as exc:
        account.last_error = str(exc.message)
        account.save(update_fields=["last_error", "updated_at"])
        raise


def get_reply_source(user, uid: str, *, folder: str = "INBOX") -> tuple[str, dict[str, Any]]:
    """내 메일 주소와, 답장할 원본의 머리글·본문입니다."""
    account = _load_account(user)
    username, password = _credentials(account)
    server = _server_for(account.provider)
    source = daum.get_reply_source(
        username, password, uid, server, folder=(folder or "").strip() or "INBOX"
    )
    own = username if "@" in username else f"{username}@{server.default_domain}"
    return own, source


def describe_attachments(user, refs: list[dict[str, Any]] | None) -> list[dict[str, Any]]:
    """발송 초안에 넣을 첨부입니다. 파일 이름·형식·크기를 붙이고, 없거나 볼 수 없으면 400·404입니다."""
    return outgoing.describe(
        user,
        refs,
        lambda uid, folder: get_message(user, uid, folder=folder),
    )


def send_message(
    user,
    *,
    to: list[str],
    subject: str,
    body: str,
    cc: list[str] | None = None,
    bcc: list[str] | None = None,
    attachments: list[outgoing.OutgoingFile] | None = None,
    attachment_refs: list[dict[str, Any]] | None = None,
    in_reply_to: dict[str, Any] | None = None,
    send_as: str = "me",
    workspace_id: int | None = None,
) -> dict[str, Any]:
    """메일을 보냅니다.

    attachments는 바이트가 있는 파일, attachment_refs는 메일 첨부나 문서함 파일을 가리키는 값입니다.
    첨부를 하나라도 가져오지 못하면 메일을 보내지 않습니다.
    in_reply_to는 답장할 원본의 {uid, folder}입니다. 상대 메일함에서 같은 대화로 묶이게 합니다.
    send_as가 representative면 회사 대표 메일로 보냅니다. 답장 원본과 받은 메일의 첨부는 그때도 본인 메일함에서 가져옵니다.
    """
    company = None
    account: UserMailAccount | RepresentativeMailAccount
    if send_as == representative.SEND_AS_REPRESENTATIVE:
        account = company = representative.sendable_account(user, workspace_id)
        server = representative.server_of(company)
    else:
        account = _load_account(user)
        server = _server_for(account.provider)
    username, password = _credentials(account)

    def own_mailbox() -> tuple[str, str, MailServer]:
        if company is None:
            return username, password, server
        own = _load_account(user)
        return (*_credentials(own), _server_for(own.provider))

    def own_attachments(uid: str, folder: str, part_ids: list[str]) -> list[tuple[str, str, bytes]]:
        own_username, own_password, own_server = own_mailbox()
        return daum.get_attachments(own_username, own_password, uid, part_ids, own_server, folder=folder)

    thread_headers: dict[str, str] = {}
    if in_reply_to:
        own_username, own_password, own_server = own_mailbox()
        thread_headers = daum.get_thread_headers(
            own_username,
            own_password,
            str(in_reply_to.get("uid") or "").strip(),
            own_server,
            folder=str(in_reply_to.get("folder") or "").strip() or "INBOX",
        )
    files = outgoing.resolve(user, attachment_refs, own_attachments, extra=attachments or [])
    # 숨은 참조는 문서를 보는 다른 멤버에게 드러나므로 문서 이력에 남기지 않습니다.
    logged = _addresses(to) + _addresses(cc)

    def log_company(error: str = "") -> None:
        if company is not None:
            representative.record_send(
                company,
                user,
                to=_addresses(to),
                cc=_addresses(cc),
                bcc=_addresses(bcc),
                subject=(subject or "").strip(),
                attachments=[filename for filename, _content, _mime in files.files],
                error=error,
            )

    try:
        sent = daum.send_message(
            username,
            password,
            server,
            to=to,
            subject=subject,
            body=body,
            cc=cc,
            bcc=bcc,
            attachments=files.files,
            thread_headers=thread_headers,
            from_address=company.address if company else "",
            from_name=company.sender_name if company else "",
        )
    except HttpError as exc:
        account.last_error = str(exc.message)
        account.save(update_fields=["last_error", "updated_at"])
        outgoing.log_documents(
            user, files.documents, recipients=logged, subject=subject or "", error=str(exc.message)
        )
        log_company(str(exc.message))
        raise
    outgoing.log_documents(user, files.documents, recipients=logged, subject=sent["subject"])
    log_company()
    _clear_error(account)
    return sent


def _addresses(values: list[str] | None) -> list[str]:
    return [item.strip() for item in values or [] if item and item.strip()]
