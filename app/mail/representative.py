"""회사 대표 메일로 보내기입니다.

- 워크스페이스마다 대표 메일 하나를 관리자가 등록합니다. 직원의 개인 메일 계정은 그대로 하나입니다.
- 소유자·관리자와 관리자가 지정한 직원만 대표 메일로 보냅니다.
- 보내기만 합니다. 대표 메일의 받은편지함을 읽는 길은 두지 않습니다.
- 받는 쪽에는 대표 주소만 보이므로 실제로 보낸 직원을 이력에 남깁니다.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Iterable
from typing import Any

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.core.validators import validate_email
from django.db import DatabaseError, transaction
from django.db.models import Q, QuerySet
from django.utils import timezone
from ninja.errors import HttpError

from mail import crypto, daum
from mail.models import RepresentativeMailAccount, RepresentativeMailLog
from mail.servers import CUSTOM_PROVIDER, MailServer, custom_server, get_server
from workspace.models import WorkspaceMember
from workspace.utils import get_membership

logger = logging.getLogger(__name__)
User = get_user_model()

SEND_AS_REPRESENTATIVE = "representative"
MANAGER_ROLES = (WorkspaceMember.Role.OWNER, WorkspaceMember.Role.ADMIN)
# 이 값이 바뀌면 저장된 비밀번호를 다른 서버나 계정에 보내지 않도록 다시 입력받습니다.
CONNECTION_FIELDS = ("provider", "username", "smtp_host", "smtp_port", "imap_host")
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")


def server_of(account: RepresentativeMailAccount) -> MailServer:
    server = get_server(account.provider)
    if server is not None:
        return server
    return custom_server(
        account.smtp_host, account.smtp_port, account.imap_host, account.address.rpartition("@")[2]
    )


def _check_connection(account: RepresentativeMailAccount, password: str) -> None:
    """도메인 메일은 서버를 직접 적으므로 어느 쪽이 틀렸는지 알려 줍니다."""
    server = server_of(account)
    for label, check in (("받는 서버(IMAP)", daum.check_imap), ("보내는 서버(SMTP)", daum.check_smtp)):
        try:
            check(account.username, password, server)
        except HttpError as exc:
            raise HttpError(exc.status_code, f"{label}: {exc.message}") from exc


def verify_stored(account: RepresentativeMailAccount) -> None:
    """저장된 앱 비밀번호로 연결을 확인하고 결과를 계정에 남깁니다."""
    try:
        _check_connection(account, crypto.decrypt_secret(account.password_encrypted))
    except HttpError as exc:
        account.is_verified = False
        account.last_error = str(exc.message)
        account.save(update_fields=["is_verified", "last_error", "updated_at"])
        raise
    _mark_verified(account)
    account.save(update_fields=["is_verified", "last_verified_at", "last_error", "updated_at"])


def _mark_verified(account: RepresentativeMailAccount) -> None:
    account.is_verified = True
    account.last_verified_at = timezone.now()
    account.last_error = ""


def _require_manager(user, workspace_id: int) -> None:
    if get_membership(user, workspace_id).role not in MANAGER_ROLES:
        raise HttpError(403, "대표 메일은 관리자만 설정할 수 있습니다.")


def get_account(user, workspace_id: int) -> RepresentativeMailAccount | None:
    """설정 화면에 쓰는 대표 메일입니다. 등록하지 않았으면 None입니다."""
    _require_manager(user, workspace_id)
    return (
        RepresentativeMailAccount.objects.filter(workspace_id=workspace_id).prefetch_related("senders").first()
    )


def _clean_address(value: str) -> str:
    address = (value or "").strip()
    try:
        validate_email(address)
    except ValidationError:
        raise HttpError(400, "보내는 주소가 올바르지 않습니다.") from None
    return address


def _sender_users(workspace_id: int, sender_ids: Iterable[int]) -> list[Any]:
    wanted = set(sender_ids)
    users = list(
        User.objects.filter(
            id__in=WorkspaceMember.objects.filter(workspace_id=workspace_id, user_id__in=wanted).values("user_id")
        )
    )
    if len(users) != len(wanted):
        raise HttpError(400, "발송 권한은 이 워크스페이스 멤버에게만 줄 수 있습니다.")
    return users


def save_account(user, workspace_id: int, data: dict[str, Any]) -> RepresentativeMailAccount | None:
    """대표 메일을 등록하거나 고칩니다. 연결을 확인한 뒤에만 저장하고, 실패하면 이전 설정을 그대로 둡니다."""
    account = get_account(user, workspace_id) or RepresentativeMailAccount(workspace_id=workspace_id)
    before = [getattr(account, name) for name in CONNECTION_FIELDS]
    custom = data["provider"] == CUSTOM_PROVIDER
    account.provider = data["provider"]
    account.address = _clean_address(data["address"])
    account.sender_name = _CONTROL.sub("", data.get("sender_name") or "").strip()
    account.username = (data.get("username") or "").strip() or account.address
    account.smtp_host = (data.get("smtp_host") or "").strip().lower() if custom else ""
    account.smtp_port = data.get("smtp_port") or 465
    account.imap_host = (data.get("imap_host") or "").strip().lower() if custom else ""
    if custom and not (account.smtp_host and account.imap_host):
        raise HttpError(400, "도메인 메일은 SMTP와 IMAP 서버 주소가 필요합니다.")
    senders = None if data.get("sender_ids") is None else _sender_users(workspace_id, data["sender_ids"])

    password = (data.get("app_password") or "").strip()
    if password:
        _check_connection(account, password)
        account.password_encrypted = crypto.encrypt_secret(password)
        _mark_verified(account)
    elif not account.password_encrypted:
        raise HttpError(400, "앱 비밀번호가 필요합니다.")
    elif before != [getattr(account, name) for name in CONNECTION_FIELDS]:
        raise HttpError(400, "메일 서버나 로그인 아이디를 바꾸면 앱 비밀번호를 다시 입력해야 합니다.")
    with transaction.atomic():
        account.save()
        if senders is not None:
            account.senders.set(senders)
    return get_account(user, workspace_id)


def delete_account(user, workspace_id: int) -> None:
    account = get_account(user, workspace_id)
    if account is None:
        raise HttpError(404, "대표 메일이 등록되어 있지 않습니다.")
    # 발송 이력은 남기고 비밀번호는 남기지 않습니다.
    account.password_encrypted = ""
    account.save(update_fields=["password_encrypted", "updated_at"])
    account.delete()


def _usable(user) -> QuerySet[RepresentativeMailAccount]:
    """지금 멤버인 워크스페이스 중 관리자이거나 발송 권한을 받은 곳의 대표 메일입니다."""
    memberships = WorkspaceMember.objects.filter(user=user, workspace__deleted_at__isnull=True)
    managed = memberships.filter(role__in=MANAGER_ROLES)
    return (
        RepresentativeMailAccount.objects.filter(workspace_id__in=memberships.values("workspace_id"))
        .filter(Q(workspace_id__in=managed.values("workspace_id")) | Q(senders=user))
        .select_related("workspace")
        .order_by("workspace_id")
        .distinct()
    )


def available(user) -> list[dict[str, Any]]:
    """내가 보낼 수 있는 대표 메일입니다. 화면과 AI가 보내는 주소를 고를 때 씁니다."""
    return [
        {
            "workspace_id": account.workspace_id,
            "workspace_name": account.workspace.name,
            "address": account.address,
            "sender_name": account.sender_name,
        }
        for account in _usable(user)
    ]


def sendable_account(user, workspace_id: int | None) -> RepresentativeMailAccount:
    """보낼 때 쓰는 대표 메일입니다. 권한은 보낼 때마다 다시 확인합니다."""
    accounts = _usable(user)
    if workspace_id is not None:
        get_membership(user, workspace_id)
        accounts = accounts.filter(workspace_id=workspace_id)
    found = list(accounts[:2])
    if len(found) > 1:
        raise HttpError(400, "보낼 수 있는 대표 메일이 여러 개입니다. workspace_id를 지정하세요.")
    if found:
        return found[0]
    registered = RepresentativeMailAccount.objects.filter(
        workspace_id__in=WorkspaceMember.objects.filter(user=user).values("workspace_id")
    )
    if workspace_id is not None:
        registered = registered.filter(workspace_id=workspace_id)
    if registered.exists():
        raise HttpError(403, "대표 메일로 보낼 권한이 없습니다. 관리자에게 발송 권한을 요청하세요.")
    raise HttpError(400, "대표 메일이 등록되어 있지 않습니다. 관리자가 메일 설정에서 먼저 등록해야 합니다.")


def record_send(
    account: RepresentativeMailAccount,
    user,
    *,
    to: list[str],
    cc: list[str],
    bcc: list[str],
    subject: str,
    attachments: list[str],
    error: str = "",
) -> None:
    """발송 이력입니다. 이력 저장이 실패해도 이미 나간 메일을 실패로 만들지 않습니다."""
    try:
        with transaction.atomic():
            RepresentativeMailLog.objects.create(
                account=account,
                user=user,
                address=account.address,
                to=to,
                cc=cc,
                bcc=bcc,
                subject=subject[:500],
                attachments=attachments,
                status=RepresentativeMailLog.Status.FAILED if error else RepresentativeMailLog.Status.SENT,
                error=error,
            )
    except DatabaseError:
        logger.exception("representative mail log failed account_id=%s user_id=%s", account.id, user.id)
