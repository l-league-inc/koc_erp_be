"""Daum·Naver IMAP/SMTP 클라이언트."""

from __future__ import annotations

import base64
import email
import imaplib
import mimetypes
import re
import smtplib
import ssl
from collections.abc import Iterator
from email.header import decode_header, make_header
from email.message import EmailMessage, Message
from email.utils import parsedate_to_datetime
from typing import Any

from ninja.errors import HttpError

from mail.servers import MailServer

_SNIPPET_LIMIT = 200
_BODY_LIMIT = 20000
_TIMEOUT = 30
_SMTP_TOO_LARGE = 552
_PART_ID = re.compile(r"^[1-9][0-9]*(?:\.[1-9][0-9]*)*$")
# EUC-KR로 선언했지만 확장 완성형(CP949) 글자를 담은 한국 메일이 많습니다.
_CHARSET_ALIASES = {
    "euc-kr": "cp949",
    "euc_kr": "cp949",
    "ks_c_5601-1987": "cp949",
    "ks_c_5601": "cp949",
    "x-windows-949": "cp949",
    "windows-949": "cp949",
}


def _ssl_context() -> ssl.SSLContext:
    return ssl.create_default_context()


def _decode_header_value(value: str | None) -> str:
    if not value:
        return ""
    try:
        return str(make_header(decode_header(value)))
    except Exception:
        return value


def _charset(part: Message) -> str:
    raw = (part.get_content_charset() or "utf-8").strip().lower()
    return _CHARSET_ALIASES.get(raw, raw)


def _decode_text(part: Message) -> str:
    """전송 인코딩(base64·QP)과 문자셋을 풀어 UTF-8 문자열로 돌려줍니다. 내용은 그대로 둡니다."""
    payload = part.get_payload(decode=True) or b""
    try:
        return payload.decode(_charset(part), errors="replace")
    except LookupError:
        return payload.decode("utf-8", errors="replace")


def _fix_raw_header(value: str) -> str:
    """8비트 원문 헤더가 surrogateescape로 들어온 경우 UTF-8 또는 CP949로 다시 읽습니다."""
    try:
        value.encode("utf-8")
        return value
    except UnicodeEncodeError:
        raw = value.encode("utf-8", errors="surrogateescape")
    for charset in ("utf-8", "cp949"):
        try:
            return raw.decode(charset)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


def _iter_leaves(msg: Message) -> Iterator[tuple[str, Message]]:
    """IMAP 섹션 번호(1, 2.1 …)와 같은 part_id로 잎 파트를 돌려줍니다."""
    if not msg.is_multipart():
        yield "1", msg
        return
    yield from _walk_children(msg, "")


def _walk_children(part: Message, prefix: str) -> Iterator[tuple[str, Message]]:
    children = part.get_payload()
    if not isinstance(children, list):
        return
    for index, child in enumerate(children, start=1):
        part_id = f"{prefix}.{index}" if prefix else str(index)
        if child.get_content_maintype() == "multipart":
            yield from _walk_children(child, part_id)
        else:
            yield part_id, child


def _part_bytes(part: Message) -> bytes:
    if part.get_content_maintype() == "message" and part.is_multipart():
        inner = part.get_payload()
        return inner[0].as_bytes() if inner else b""
    return part.get_payload(decode=True) or b""


def _part_filename(part_id: str, part: Message) -> str:
    raw = part.get_filename()
    name = _fix_raw_header(_decode_header_value(raw)).strip() if raw else ""
    if name:
        return name
    ctype = part.get_content_type()
    extension = ".eml" if ctype == "message/rfc822" else (mimetypes.guess_extension(ctype) or "")
    return f"part-{part_id}{extension}"


def _content_id(part: Message) -> str | None:
    raw = part.get("Content-ID")
    if not raw:
        return None
    cleaned = str(raw).strip().strip("<>").strip()
    return cleaned or None


def _extract_parts(msg: Message) -> tuple[str, str, list[dict[str, Any]]]:
    """화면용 원본 HTML, 원본 텍스트, 첨부 메타를 나눕니다. 자르거나 태그를 지우지 않습니다."""
    html: str | None = None
    text: str | None = None
    attachments: list[dict[str, Any]] = []
    for part_id, part in _iter_leaves(msg):
        disposition = part.get_content_disposition()
        ctype = part.get_content_type()
        if disposition != "attachment":
            if ctype == "text/html" and html is None:
                html = _decode_text(part)
                continue
            if ctype == "text/plain" and text is None:
                text = _decode_text(part)
                continue
        content_id = _content_id(part)
        attachments.append(
            {
                "part_id": part_id,
                "filename": _part_filename(part_id, part),
                "content_type": ctype,
                "size": len(_part_bytes(part)),
                "inline": disposition == "inline" or (disposition is None and content_id is not None),
                "content_id": content_id,
            }
        )
    return html or "", text or "", attachments


def _message_body(msg: email.message.Message) -> str:
    if msg.is_multipart():
        plain_parts: list[str] = []
        html_parts: list[str] = []
        for part in msg.walk():
            if part.get_content_maintype() == "multipart":
                continue
            if part.get_content_disposition() == "attachment":
                continue
            text = _decode_text(part)
            ctype = part.get_content_type()
            if ctype == "text/plain":
                plain_parts.append(text)
            elif ctype == "text/html":
                html_parts.append(text)
        if plain_parts:
            return "\n".join(plain_parts)[:_BODY_LIMIT]
        if html_parts:
            stripped = re.sub(r"<[^>]+>", " ", "\n".join(html_parts))
            return re.sub(r"\s+", " ", stripped).strip()[:_BODY_LIMIT]
        return ""
    text = _decode_text(msg)
    if msg.get_content_type() == "text/html":
        stripped = re.sub(r"<[^>]+>", " ", text)
        return re.sub(r"\s+", " ", stripped).strip()[:_BODY_LIMIT]
    return text[:_BODY_LIMIT]


def _parse_date(value: str | None) -> str | None:
    if not value:
        return None
    try:
        return parsedate_to_datetime(value).isoformat()
    except Exception:
        return value


def _imap_login(username: str, password: str, server: MailServer) -> imaplib.IMAP4_SSL:
    try:
        client = imaplib.IMAP4_SSL(
            server.imap_host,
            server.imap_port,
            ssl_context=_ssl_context(),
            timeout=_TIMEOUT,
        )
        client.login(username, password)
        return client
    except imaplib.IMAP4.error as exc:
        raise HttpError(400, "메일 서버 로그인이 실패했습니다.") from exc
    except OSError as exc:
        raise HttpError(502, "메일 서버에 연결할 수 없습니다.") from exc


def _mailbox_name(folder: str) -> str:
    """폴더 이름을 IMAP 인자로 바꿉니다. imaplib은 따옴표를 붙이지 않아 공백이 있으면 명령이 깨집니다."""
    if any(ord(char) < 32 or ord(char) == 127 for char in folder):
        raise HttpError(400, "메일함 폴더 이름이 올바르지 않습니다.")
    name = folder
    if not folder.isascii():
        # 한글 이름은 수정된 UTF-7입니다(RFC 3501 5.1.3). 이미 변환된 ASCII 이름은 그대로 둡니다.
        name = re.sub(
            r"[^\x20-\x7e]+",
            lambda match: "&"
            + base64.b64encode(match.group().encode("utf-16-be")).decode("ascii").rstrip("=").replace("/", ",")
            + "-",
            folder.replace("&", "&-"),
        )
    escaped = name.replace("\\", "\\\\").replace('"', '\\"')
    return f'"{escaped}"'


def _open_folder(client: imaplib.IMAP4_SSL, folder: str) -> None:
    """폴더를 읽기 전용으로 엽니다. 서버가 이름을 거절하면 400, 연결이 끊기면 502입니다."""
    mailbox = _mailbox_name(folder)
    try:
        status, _ = client.select(mailbox, readonly=True)
    except (imaplib.IMAP4.abort, OSError) as exc:
        raise HttpError(502, "메일 서버에 연결할 수 없습니다.") from exc
    except imaplib.IMAP4.error as exc:
        raise HttpError(400, "메일함 폴더를 열 수 없습니다.") from exc
    if status != "OK":
        raise HttpError(400, "메일함 폴더를 열 수 없습니다.")


def _close_smtp(client: smtplib.SMTP | None) -> None:
    if client is None:
        return
    try:
        client.quit()
    except Exception:
        try:
            client.close()
        except Exception:
            pass


def _smtp_ssl_login(username: str, password: str, host: str, port: int) -> smtplib.SMTP_SSL:
    try:
        client = smtplib.SMTP_SSL(host, port, context=_ssl_context(), timeout=_TIMEOUT)
        client.login(username, password)
        return client
    except smtplib.SMTPAuthenticationError as exc:
        raise HttpError(400, "메일 서버 로그인이 실패했습니다.") from exc
    except (smtplib.SMTPException, OSError) as exc:
        raise HttpError(502, "메일 서버에 연결할 수 없습니다.") from exc


def _smtp_login(username: str, password: str, server: MailServer) -> smtplib.SMTP:
    if server.smtp_mode == "ssl":
        return _smtp_ssl_login(username, password, server.smtp_host, server.smtp_port)
    client: smtplib.SMTP | None = None
    try:
        client = smtplib.SMTP(server.smtp_host, server.smtp_port, timeout=_TIMEOUT)
        client.ehlo()
        if not client.has_extn("starttls"):
            raise OSError("STARTTLS unavailable")
        client.starttls(context=_ssl_context())
        client.ehlo()
        client.login(username, password)
        return client
    except smtplib.SMTPAuthenticationError as exc:
        _close_smtp(client)
        raise HttpError(400, "메일 서버 로그인이 실패했습니다.") from exc
    except HttpError:
        _close_smtp(client)
        raise
    except (smtplib.SMTPException, OSError, ssl.SSLError) as exc:
        _close_smtp(client)
        if server.smtp_ssl_port is None:
            raise HttpError(502, "메일 서버에 연결할 수 없습니다.") from exc
        return _smtp_ssl_login(username, password, server.smtp_host, server.smtp_ssl_port)


def test_connection(username: str, password: str, server: MailServer) -> None:
    imap_client = _imap_login(username, password, server)
    try:
        imap_client.logout()
    except Exception:
        pass
    smtp_client = _smtp_login(username, password, server)
    try:
        smtp_client.quit()
    except Exception:
        pass


def _uid_tokens(data: list) -> list[bytes]:
    raw = data[0] if data else b""
    if not isinstance(raw, (bytes, bytearray)):
        return []
    return [item for item in raw.split() if item]


def _uidvalidity(client: imaplib.IMAP4_SSL) -> int:
    _status, data = client.response("UIDVALIDITY")
    if not data or data[0] in (None, b""):
        return 0
    try:
        return int(data[0])
    except (TypeError, ValueError):
        return 0


def _summaries(client: imaplib.IMAP4_SSL, uids: list[bytes], folder: str) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    for uid in uids:
        status, fetched = client.uid(
            "fetch",
            uid,
            "(FLAGS BODY.PEEK[HEADER.FIELDS (FROM SUBJECT DATE)] BODY.PEEK[TEXT]<0.400>)",
        )
        if status != "OK" or not fetched or fetched[0] is None:
            continue
        flags_blob = ""
        header_blob = b""
        text_blob = b""
        for part in fetched:
            if not isinstance(part, tuple) or len(part) < 2:
                if isinstance(part, (bytes, bytearray)):
                    flags_blob += part.decode("utf-8", errors="ignore")
                continue
            meta = part[0]
            if isinstance(meta, (bytes, bytearray)):
                flags_blob += meta.decode("utf-8", errors="ignore")
            payload = part[1] if isinstance(part[1], (bytes, bytearray)) else b""
            if isinstance(meta, (bytes, bytearray)) and b"HEADER" in meta.upper():
                header_blob = payload
            else:
                text_blob = payload
        msg = email.message_from_bytes(header_blob or b"")
        snippet = ""
        if text_blob:
            snippet = re.sub(r"\s+", " ", text_blob.decode("utf-8", errors="replace")).strip()
            snippet = snippet[:_SNIPPET_LIMIT]
        flags = []
        if "\\Seen" in flags_blob:
            flags.append("seen")
        if "\\Flagged" in flags_blob:
            flags.append("flagged")
        if "\\Seen" not in flags_blob:
            flags.append("unseen")
        items.append(
            {
                "uid": uid.decode("ascii") if isinstance(uid, (bytes, bytearray)) else str(uid),
                "folder": folder,
                "subject": _decode_header_value(msg.get("Subject")),
                "sender": _decode_header_value(msg.get("From")),
                "date": _parse_date(msg.get("Date")),
                "flags": flags,
                "snippet": snippet,
            }
        )
    return items


def list_messages(
    username: str,
    password: str,
    server: MailServer,
    *,
    folder: str = "INBOX",
    limit: int = 20,
    unread_only: bool = False,
) -> list[dict[str, Any]]:
    limit = max(1, min(int(limit or 20), 50))
    client = _imap_login(username, password, server)
    try:
        _open_folder(client, folder)
        criteria = "UNSEEN" if unread_only else "ALL"
        status, data = client.uid("search", None, criteria)
        if status != "OK":
            raise HttpError(502, "메일 목록을 가져오지 못했습니다.")
        uids = _uid_tokens(data)
        selected = list(reversed(uids[-limit:]))
        return _summaries(client, selected, folder)
    finally:
        try:
            client.logout()
        except Exception:
            pass


def inbox_since(
    username: str,
    password: str,
    server: MailServer,
    *,
    after_uid: int | None,
    limit: int = 20,
    backfill: bool = False,
) -> dict[str, Any]:
    """받은편지함에서 after_uid보다 큰 메일을 오래된 순으로 가져옵니다.

    after_uid가 None이면 현재 마지막 UID를 돌려줍니다. backfill이면 최근 limit통의
    머리글도 함께 돌려줍니다. 호출하는 쪽은 이 메일을 알림 없이 보관만 합니다.
    """
    limit = max(1, min(int(limit or 20), 20))
    client = _imap_login(username, password, server)
    try:
        status, _ = client.select("INBOX", readonly=True)
        if status != "OK":
            raise HttpError(502, "메일함 폴더를 열 수 없습니다.")
        validity = _uidvalidity(client)
        if after_uid is None:
            status, data = client.uid("search", None, "ALL")
            if status != "OK":
                raise HttpError(502, "메일 목록을 가져오지 못했습니다.")
            uids = _uid_tokens(data)
            highest = int(uids[-1]) if uids else 0
            recent = _summaries(client, uids[-limit:], "INBOX") if backfill and uids else []
            return {"uidvalidity": validity, "highest": highest, "messages": recent}
        start = int(after_uid) + 1
        status, data = client.uid("search", None, f"UID {start}:*")
        if status != "OK":
            raise HttpError(502, "메일 목록을 가져오지 못했습니다.")
        chosen = [uid for uid in _uid_tokens(data) if int(uid) >= start][:limit]
        messages = _summaries(client, chosen, "INBOX")
        highest = int(chosen[-1]) if chosen else int(after_uid)
        return {"uidvalidity": validity, "highest": highest, "messages": messages}
    finally:
        try:
            client.logout()
        except Exception:
            pass


def _fetch_raw(
    username: str,
    password: str,
    uid: str,
    server: MailServer,
    folder: str,
) -> tuple[str, bytes]:
    """메일 원문과 FLAGS 문자열을 읽기 전용으로 가져옵니다. 읽음 표시는 바꾸지 않습니다."""
    if not uid or not str(uid).isdigit():
        raise HttpError(400, "메일 uid가 올바르지 않습니다.")
    client = _imap_login(username, password, server)
    try:
        _open_folder(client, folder)
        status, fetched = client.uid("fetch", str(uid), "(FLAGS BODY.PEEK[])")
        if status != "OK" or not fetched or fetched[0] is None:
            raise HttpError(404, "메일을 찾을 수 없습니다.")
        flags_blob = ""
        raw = b""
        for part in fetched:
            if isinstance(part, tuple) and len(part) >= 2:
                meta = part[0]
                if isinstance(meta, (bytes, bytearray)):
                    flags_blob += meta.decode("utf-8", errors="ignore")
                if isinstance(part[1], (bytes, bytearray)):
                    raw = bytes(part[1])
            elif isinstance(part, (bytes, bytearray)):
                flags_blob += part.decode("utf-8", errors="ignore")
        if not raw:
            raise HttpError(404, "메일을 찾을 수 없습니다.")
        return flags_blob, raw
    finally:
        try:
            client.logout()
        except Exception:
            pass


def get_message(
    username: str,
    password: str,
    uid: str,
    server: MailServer,
    *,
    folder: str = "INBOX",
) -> dict[str, Any]:
    flags_blob, raw = _fetch_raw(username, password, uid, server, folder)
    msg = email.message_from_bytes(raw)
    flags = []
    if "\\Seen" in flags_blob:
        flags.append("seen")
    if "\\Flagged" in flags_blob:
        flags.append("flagged")
    if "\\Seen" not in flags_blob:
        flags.append("unseen")
    html, text, attachments = _extract_parts(msg)
    return {
        "uid": str(uid),
        "folder": folder,
        "subject": _decode_header_value(msg.get("Subject")),
        "sender": _decode_header_value(msg.get("From")),
        "to": _decode_header_value(msg.get("To")),
        "cc": _decode_header_value(msg.get("Cc")),
        "date": _parse_date(msg.get("Date")),
        "flags": flags,
        "body": _message_body(msg),
        "html": html,
        "text": text,
        "attachments": attachments,
    }


def get_attachment(
    username: str,
    password: str,
    uid: str,
    part_id: str,
    server: MailServer,
    *,
    folder: str = "INBOX",
) -> tuple[str, str, bytes]:
    """첨부·본문 속 이미지 파트 원본을 (파일명, Content-Type, 바이트)로 돌려줍니다."""
    return get_attachments(username, password, uid, [part_id], server, folder=folder)[0]


def get_attachments(
    username: str,
    password: str,
    uid: str,
    part_ids: list[str],
    server: MailServer,
    *,
    folder: str = "INBOX",
) -> list[tuple[str, str, bytes]]:
    """한 메일의 첨부 여러 개를 원문을 한 번만 받아 part_ids 순서로 돌려줍니다."""
    if any(not _PART_ID.match(part_id or "") for part_id in part_ids):
        raise HttpError(400, "첨부 번호가 올바르지 않습니다.")
    _, raw = _fetch_raw(username, password, uid, server, folder)
    parts = dict(_iter_leaves(email.message_from_bytes(raw)))
    files: list[tuple[str, str, bytes]] = []
    for part_id in part_ids:
        part = parts.get(part_id)
        if part is None:
            raise HttpError(404, "첨부를 찾을 수 없습니다.")
        content_type = part.get_content_type()
        if part.get_content_maintype() == "text":
            charset = part.get_content_charset()
            if charset:
                content_type = f"{content_type}; charset={charset}"
        files.append((_part_filename(part_id, part), content_type, _part_bytes(part)))
    return files


def send_message(
    username: str,
    password: str,
    server: MailServer,
    *,
    to: list[str],
    subject: str,
    body: str,
    cc: list[str] | None = None,
    bcc: list[str] | None = None,
    attachments: list[tuple[str, bytes, str]] | None = None,
) -> dict[str, Any]:
    recipients = [item.strip() for item in (to or []) if item and item.strip()]
    if not recipients:
        raise HttpError(400, "받는 사람이 필요합니다.")
    cc_list = [item.strip() for item in (cc or []) if item and item.strip()]
    bcc_list = [item.strip() for item in (bcc or []) if item and item.strip()]
    subject_text = (subject or "").strip()
    if not subject_text:
        raise HttpError(400, "제목이 필요합니다.")
    body_text = body or ""
    from_addr = username if "@" in username else f"{username}@{server.default_domain}"
    message = EmailMessage()
    message["From"] = from_addr
    message["To"] = ", ".join(recipients)
    if cc_list:
        message["Cc"] = ", ".join(cc_list)
    message["Subject"] = subject_text
    message.set_content(body_text)
    for filename, content, mime in attachments or []:
        maintype, subtype = mime.split("/", 1)
        message.add_attachment(content, maintype=maintype, subtype=subtype, filename=filename)
    all_recipients = recipients + cc_list + bcc_list
    client = _smtp_login(username, password, server)
    try:
        client.send_message(message, from_addr=from_addr, to_addrs=all_recipients)
    except smtplib.SMTPResponseException as exc:
        if exc.smtp_code == _SMTP_TOO_LARGE:
            raise HttpError(400, "메일 용량이 메일 서버의 한도를 넘었습니다. 첨부를 줄여 주세요.") from exc
        raise HttpError(502, "메일 발송에 실패했습니다.") from exc
    except (smtplib.SMTPException, OSError) as exc:
        raise HttpError(502, "메일 발송에 실패했습니다.") from exc
    finally:
        try:
            client.quit()
        except Exception:
            pass
    return {
        "sender": from_addr,
        "to": recipients,
        "cc": cc_list,
        "bcc": bcc_list,
        "subject": subject_text,
        "attachments": [
            {"filename": filename, "content_type": mime, "size": len(content)}
            for filename, content, mime in attachments or []
        ],
    }
