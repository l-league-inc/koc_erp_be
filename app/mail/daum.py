"""Daum·Naver IMAP/SMTP 클라이언트."""

from __future__ import annotations

import base64
import email
import imaplib
import logging
import mimetypes
import re
import smtplib
import ssl
import time
from collections.abc import Iterator
from email.header import decode_header, make_header
from email.headerregistry import HeaderRegistry, UnstructuredHeader
from email import policy
from email.message import EmailMessage, Message
from email.utils import formatdate, getaddresses, make_msgid, parsedate_to_datetime
from typing import Any

from ninja.errors import HttpError

from mail.servers import MailServer

logger = logging.getLogger("django")

# 제공자마다 다른 보낸편지함 이름 대신 쓰는 공통 값입니다.
SENT_FOLDER = "sent"
# 서버가 \Sent 표시를 주지 않을 때 이 순서로 찾습니다.
_SENT_NAMES = ("Sent Messages", "Sent", "Sent Items", "Sent Mail", "보낸메일함", "보낸편지함")
_LIST_LINE = re.compile(rb'^\((?P<flags>[^)]*)\) (?:"(?:[^"\\]|\\.)*"|NIL) (?P<name>.+)$', re.DOTALL)
_MESSAGE_ID = re.compile(r"<[^<>\s]+>")
_REFERENCES_LIMIT = 20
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


class _MessageIdList(UnstructuredHeader):
    """Message-ID 목록입니다. 기본 접기는 긴 id를 =?utf-8?q?…로 바꿔 대화 묶기를 깨므로 id 사이에서만 접습니다."""

    def fold(self, *, policy) -> str:
        return f"{self.name}: {f'{policy.linesep} '.join(str(self).split())}{policy.linesep}"


_HEADERS = HeaderRegistry()
for _name in ("in-reply-to", "references"):
    _HEADERS.map_to_type(_name, _MessageIdList)
_SEND_POLICY = policy.default.clone(header_factory=_HEADERS)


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


def _sent_mailbox(client: imaplib.IMAP4_SSL) -> str | None:
    """보낸편지함의 IMAP 인자입니다. 서버의 \\Sent 표시를 먼저 보고, 없으면 흔한 이름으로 찾습니다."""
    status, lines = client.list()
    if status != "OK":
        return None
    by_name: dict[str, str] = {}
    for line in lines or []:
        if isinstance(line, tuple):
            # 이름이 리터럴({길이})로 오면 (머리, 이름) 두 조각입니다.
            head, name = line[0], line[1]
            match = _LIST_LINE.match(head)
            quoted = b'"' + name.replace(b"\\", b"\\\\").replace(b'"', b'\\"') + b'"'
        elif isinstance(line, (bytes, bytearray)):
            match = _LIST_LINE.match(bytes(line))
            raw = match["name"].strip() if match else b""
            quoted = raw if raw.startswith(b'"') else b'"' + raw + b'"'
        else:
            continue
        if match is None:
            continue
        mailbox = quoted.decode("ascii", errors="replace")
        flags = match["flags"].lower().split()
        if b"\\noselect" in flags:
            continue
        if b"\\sent" in flags:
            return mailbox
        by_name.setdefault(mailbox.lower(), mailbox)
    for name in _SENT_NAMES:
        found = by_name.get(_mailbox_name(name).lower())
        if found is not None:
            return found
    return None


def _open_folder(client: imaplib.IMAP4_SSL, folder: str) -> None:
    """폴더를 읽기 전용으로 엽니다. 서버가 이름을 거절하면 400, 연결이 끊기면 502입니다."""
    try:
        mailbox = _sent_mailbox(client) if folder == SENT_FOLDER else _mailbox_name(folder)
    except (imaplib.IMAP4.error, OSError) as exc:
        raise HttpError(502, "메일 서버에 연결할 수 없습니다.") from exc
    if mailbox is None:
        raise HttpError(400, "보낸편지함을 찾을 수 없습니다.")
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
            "(FLAGS BODY.PEEK[HEADER.FIELDS (FROM TO SUBJECT DATE)] BODY.PEEK[TEXT]<0.400>)",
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
                "to": _decode_header_value(msg.get("To")),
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


def _header_text(msg: Message, name: str) -> str:
    return str(msg.get(name) or "").replace("\r", "").replace("\n", " ")


def get_reply_source(
    username: str,
    password: str,
    uid: str,
    server: MailServer,
    *,
    folder: str = "INBOX",
) -> dict[str, Any]:
    """답장에 필요한 원본의 머리글과 정리 본문입니다. 주소는 (이름, 주소) 목록입니다."""
    _flags, raw = _fetch_raw(username, password, uid, server, folder)
    msg = email.message_from_bytes(raw)

    def addresses(name: str) -> list[tuple[str, str]]:
        values = [_header_text(msg, name)]
        return [
            (_fix_raw_header(_decode_header_value(label)), address)
            for label, address in getaddresses(values)
            if "@" in address
        ]

    return {
        "subject": _fix_raw_header(_decode_header_value(_header_text(msg, "Subject"))),
        "from": addresses("From"),
        "reply_to": addresses("Reply-To"),
        "to": addresses("To"),
        "cc": addresses("Cc"),
        "date": _parse_date(msg.get("Date")),
        "body": _message_body(msg),
    }


def get_thread_headers(
    username: str,
    password: str,
    uid: str,
    server: MailServer,
    *,
    folder: str = "INBOX",
) -> dict[str, str]:
    """답장에 넣을 In-Reply-To와 References입니다. 원본에 Message-ID가 없으면 빈 값입니다."""
    if not uid or not str(uid).isdigit():
        raise HttpError(400, "메일 uid가 올바르지 않습니다.")
    client = _imap_login(username, password, server)
    try:
        _open_folder(client, folder)
        status, fetched = client.uid(
            "fetch", str(uid), "(BODY.PEEK[HEADER.FIELDS (MESSAGE-ID REFERENCES IN-REPLY-TO)])"
        )
        raw = next(
            (bytes(part[1]) for part in fetched or [] if isinstance(part, tuple) and len(part) >= 2),
            None,
        )
        if status != "OK" or raw is None:
            raise HttpError(404, "답장할 원본 메일을 찾을 수 없습니다.")
    finally:
        try:
            client.logout()
        except Exception:
            pass
    msg = email.message_from_bytes(raw)
    original = _MESSAGE_ID.findall(_header_text(msg, "Message-ID"))
    if not original:
        return {}
    # RFC 5322 3.6.4: References가 없으면 하나뿐인 In-Reply-To를 앞에 둡니다.
    chain = _MESSAGE_ID.findall(_header_text(msg, "References"))
    if not chain:
        parents = _MESSAGE_ID.findall(_header_text(msg, "In-Reply-To"))
        chain = parents if len(parents) == 1 else []
    chain = [item for item in dict.fromkeys(chain) if item != original[0]]
    if len(chain) >= _REFERENCES_LIMIT:
        # 대화의 첫 메일과 가까운 메일만 남깁니다.
        chain = [chain[0], *chain[-(_REFERENCES_LIMIT - 2) :]]
    return {"In-Reply-To": original[0], "References": " ".join([*chain, original[0]])}


def _save_to_sent(
    username: str, password: str, server: MailServer, message: EmailMessage, bcc: list[str]
) -> bool:
    """보낸 메일을 보낸편지함에 넣습니다. 이미 나간 메일이라 실패해도 오류를 내지 않습니다."""
    client: imaplib.IMAP4_SSL | None = None
    try:
        client = _imap_login(username, password, server)
        mailbox = _sent_mailbox(client)
        if mailbox is None:
            logger.warning("mail sent folder not found provider=%s", server.provider)
            return False
        # 메일 서버가 SMTP 발송분을 스스로 저장했으면 두 번 넣지 않습니다.
        status, _ = client.select(mailbox, readonly=True)
        if status == "OK":
            status, found = client.uid("search", None, "HEADER", "Message-ID", f'"{message["Message-ID"]}"')
            if status == "OK" and _uid_tokens(found):
                return True
        if bcc:
            message["Bcc"] = ", ".join(bcc)
        status, _ = client.append(
            mailbox,
            "(\\Seen)",
            imaplib.Time2Internaldate(time.time()),
            message.as_bytes(policy=_SEND_POLICY.clone(linesep="\r\n")),
        )
        return status == "OK"
    except Exception:
        logger.warning("mail sent copy failed provider=%s", server.provider, exc_info=True)
        return False
    finally:
        if client is not None:
            try:
                client.logout()
            except Exception:
                pass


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
    thread_headers: dict[str, str] | None = None,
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
    message = EmailMessage(policy=_SEND_POLICY)
    message["From"] = from_addr
    message["To"] = ", ".join(recipients)
    if cc_list:
        message["Cc"] = ", ".join(cc_list)
    message["Subject"] = subject_text
    # 보낸편지함 사본과 상대가 받는 메일이 같은 메일로 묶이도록 여기서 정합니다.
    message["Date"] = formatdate(localtime=True)
    message["Message-ID"] = make_msgid(domain=from_addr.rpartition("@")[2])
    for name, value in (thread_headers or {}).items():
        message[name] = value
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
    saved = _save_to_sent(username, password, server, message, bcc_list)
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
        "saved_to_sent": saved,
    }
