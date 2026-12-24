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
import unicodedata
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import date, timedelta
from email.header import decode_header, make_header
from email.headerregistry import Address, HeaderRegistry, UnstructuredHeader
from email import policy
from email.message import EmailMessage, Message
from email.utils import formatdate, getaddresses, make_msgid, parsedate_to_datetime
from typing import Any

from ninja.errors import HttpError

from mail.servers import MailServer

logger = logging.getLogger("django")

# 제공자마다 다른 보낸편지함 이름 대신 쓰는 공통 값입니다.
SENT_FOLDER = "sent"
# 서버가 \Sent 표시를 주지 않을 때 이 순서로 찾습니다. Daum 웹메일의 보낸편지함을 먼저 봅니다.
_SENT_NAMES = ("보낸편지함", "보낸메일함", "Sent Messages", "Sent", "Sent Items", "Sent Mail")
_FOLDER_ROLES = {"\\sent": "sent", "\\drafts": "drafts", "\\trash": "trash", "\\junk": "junk"}
_LIST_LINE = re.compile(rb'^\((?P<flags>[^)]*)\) (?:"(?:[^"\\]|\\.)*"|NIL) (?P<name>.+)$', re.DOTALL)
_MESSAGE_ID = re.compile(r"<[^<>\s]+>")
_REFERENCES_LIMIT = 20
_SNIPPET_LIMIT = 200
_BODY_LIMIT = 20000
_TIMEOUT = 30
_SMTP_TOO_LARGE = 552
_PART_ID = re.compile(r"^[1-9][0-9]*(?:\.[1-9][0-9]*)*$")
# 검색 한 번에 머리글을 확인하는 양입니다. 넘으면 이어서 찾을 위치를 돌려줍니다.
_SEARCH_BATCH = 200
_SEARCH_SCAN_LIMIT = 2000
_SEARCH_SECONDS = 10.0
_FETCH_UID = re.compile(rb"\bUID (\d+)", re.IGNORECASE)
# strftime의 %b는 서버 언어 설정을 따르므로 IMAP 날짜에 쓰지 않습니다.
_IMAP_MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")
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


@dataclass(frozen=True)
class _Mailbox:
    """서버 LIST 한 줄입니다. args는 IMAP 명령에 넣어 볼 값(앞에서부터), name은 사람이 읽는 이름입니다."""

    args: tuple[str | bytes, ...]
    name: str
    flags: frozenset[str]

    @property
    def arg(self) -> str | bytes:
        return self.args[0]

    @property
    def selectable(self) -> bool:
        return "\\noselect" not in self.flags and "\\nonexistent" not in self.flags


def _decode_mutf7(name: str) -> str:
    """수정된 UTF-7(RFC 3501 5.1.3) 폴더 이름을 읽을 수 있는 글자로 바꿉니다. 깨진 조각은 그대로 둡니다."""

    def piece(match: re.Match[str]) -> str:
        body = match.group(1)
        if not body:
            return "&"
        data = body.replace(",", "/")
        try:
            return base64.b64decode(data + "=" * (-len(data) % 4)).decode("utf-16-be")
        except (ValueError, UnicodeDecodeError):
            return match.group(0)

    return re.sub(r"&([A-Za-z0-9+,]*)-", piece, name)


def _normalized(name: str) -> str:
    """띄어쓰기·대소문자만 다른 이름은 같은 폴더로 봅니다."""
    return re.sub(r"\s+", "", name).casefold()


def _leaf_key(name: str) -> str:
    """INBOX.Sent, INBOX/보낸편지함처럼 계층 안에 있는 폴더는 마지막 조각으로 봅니다."""
    return _normalized(re.split(r"[/.]", name)[-1])


_SENT_KEYS = tuple(_normalized(name) for name in _SENT_NAMES)


def _quote_raw(raw: bytes) -> bytes:
    return b'"' + raw.replace(b"\\", b"\\\\").replace(b'"', b'\\"') + b'"'


def _list_mailboxes(client: imaplib.IMAP4_SSL) -> list[_Mailbox]:
    """서버의 폴더 목록입니다. 규격과 달리 UTF-8 이름을 그대로 주는 서버도 읽습니다."""
    status, lines = client.list()
    if status != "OK":
        return []
    boxes: list[_Mailbox] = []
    for line in lines or []:
        if isinstance(line, tuple):
            # 이름이 리터럴({길이})로 오면 (머리, 이름) 두 조각입니다.
            match = _LIST_LINE.match(bytes(line[0]))
            raw = bytes(line[1])
        elif isinstance(line, (bytes, bytearray)):
            match = _LIST_LINE.match(bytes(line))
            raw = match["name"].strip() if match else b""
            if len(raw) >= 2 and raw.startswith(b'"') and raw.endswith(b'"'):
                raw = re.sub(rb"\\(.)", rb"\1", raw[1:-1])
        else:
            continue
        if match is None or not raw:
            continue
        flags = frozenset(match["flags"].decode("ascii", errors="replace").lower().split())
        try:
            try:
                text = raw.decode("ascii")
            except UnicodeDecodeError:
                # 수정된 UTF-7 대신 UTF-8을 그대로 주는 서버입니다. 변환한 이름과 받은 그대로를 차례로 써 봅니다.
                name = raw.decode("utf-8", errors="replace")
                args: tuple[str | bytes, ...] = (_mailbox_name(name), _quote_raw(raw))
            else:
                name = _decode_mutf7(text)
                args = (_mailbox_name(text),)
        except HttpError:
            continue
        boxes.append(_Mailbox(args=args, name=name, flags=flags))
    return boxes


def _sent_candidates(boxes: list[_Mailbox]) -> list[_Mailbox]:
    """보낸편지함 후보를 고를 순서대로 둡니다. \\Sent 표시가 먼저이고, 그다음 흔한 이름 순입니다."""
    usable = [box for box in boxes if box.selectable]
    found = [box for box in usable if "\\sent" in box.flags]
    for key in _SENT_KEYS:
        found.extend(box for box in usable if _leaf_key(box.name) == key and box not in found)
    return found


def _sent_mailbox(client: imaplib.IMAP4_SSL) -> str | bytes | None:
    """보낸편지함의 첫 후보 IMAP 인자입니다. 서버의 \\Sent 표시를 먼저 보고, 없으면 흔한 이름으로 찾습니다."""
    candidates = _sent_candidates(_list_mailboxes(client))
    return candidates[0].arg if candidates else None


def _examine(client: imaplib.IMAP4_SSL, mailbox: str | bytes) -> bool:
    """폴더를 읽기 전용으로 열어 봅니다. 서버가 거절하면 False, 연결이 끊기면 502입니다."""
    try:
        status, _ = client.select(mailbox, readonly=True)
    except (imaplib.IMAP4.abort, OSError) as exc:
        raise HttpError(502, "메일 서버에 연결할 수 없습니다.") from exc
    except imaplib.IMAP4.error:
        return False
    return status == "OK"


def _examine_box(client: imaplib.IMAP4_SSL, box: _Mailbox, *, skip: str | bytes | None = None) -> bool:
    return any(_examine(client, arg) for arg in box.args if arg != skip)


def _boxes(client: imaplib.IMAP4_SSL) -> list[_Mailbox]:
    try:
        return _list_mailboxes(client)
    except (imaplib.IMAP4.error, OSError) as exc:
        raise HttpError(502, "메일 서버에 연결할 수 없습니다.") from exc


def _open_folder(client: imaplib.IMAP4_SSL, folder: str) -> None:
    """폴더를 읽기 전용으로 엽니다. 서버가 이름을 거절하면 400, 연결이 끊기면 502입니다.

    이름 그대로 열리지 않으면 서버 폴더 목록에서 띄어쓰기·대소문자만 다른 폴더를 찾고,
    보낸편지함 별칭(보낸편지함, Sent Messages 등)이면 실제 보낸편지함을 찾아 다시 엽니다.
    """
    if folder != SENT_FOLDER:
        mailbox = _mailbox_name(folder)
        if _examine(client, mailbox):
            return
        boxes = _boxes(client)
        wanted = _normalized(folder)
        retry = [box for box in boxes if box.selectable and _normalized(box.name) == wanted]
        if wanted in _SENT_KEYS:
            retry.extend(box for box in _sent_candidates(boxes) if box not in retry)
        if any(_examine_box(client, box, skip=mailbox) for box in retry):
            return
        raise HttpError(400, "메일함 폴더를 열 수 없습니다.")
    boxes = _boxes(client)
    candidates = _sent_candidates(boxes)
    if not candidates:
        logger.warning("mail sent folder not found folders=%s", [box.name for box in boxes])
        raise HttpError(400, "보낸편지함을 찾을 수 없습니다.")
    if any(_examine_box(client, box) for box in candidates):
        return
    logger.warning("mail sent folder refused candidates=%s", [box.name for box in candidates])
    raise HttpError(400, "메일함 폴더를 열 수 없습니다.")


def _folder_role(box: _Mailbox, sent: _Mailbox | None) -> str:
    if box.name.upper() == "INBOX":
        return "inbox"
    if box == sent:
        return "sent"
    for flag, role in _FOLDER_ROLES.items():
        if flag in box.flags and role != "sent":
            return role
    return ""


def list_folders(username: str, password: str, server: MailServer) -> list[dict[str, Any]]:
    """메일함 폴더 목록입니다. name을 메일 목록의 folder로 그대로 넘깁니다."""
    client = _imap_login(username, password, server)
    try:
        boxes = _boxes(client)
        candidates = _sent_candidates(boxes)
        sent = candidates[0] if candidates else None
        return [
            {
                "name": box.name,
                "role": _folder_role(box, sent),
                "selectable": box.selectable,
                "flags": sorted(flag.lstrip("\\") for flag in box.flags),
            }
            for box in boxes
        ]
    finally:
        try:
            client.logout()
        except Exception:
            pass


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


def check_imap(username: str, password: str, server: MailServer) -> None:
    client = _imap_login(username, password, server)
    try:
        client.logout()
    except Exception:
        pass


def check_smtp(username: str, password: str, server: MailServer) -> None:
    client = _smtp_login(username, password, server)
    try:
        client.quit()
    except Exception:
        pass


def test_connection(username: str, password: str, server: MailServer) -> None:
    check_imap(username, password, server)
    check_smtp(username, password, server)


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


@dataclass(frozen=True)
class _SearchHeader:
    sender: str
    subject: str
    received: date | None


def _imap_date(value: date) -> str:
    return f"{value.day:02d}-{_IMAP_MONTHS[value.month - 1]}-{value.year}"


def _date_criteria(start_date: date | None, end_date: date | None) -> list[str]:
    """서버의 날짜 검색은 서버 시간대를 따르므로 앞뒤로 하루씩 넓게 찾고, 정확한 날짜는 받은 뒤에 거릅니다."""
    criteria: list[str] = []
    if start_date is not None:
        criteria += ["SINCE", _imap_date(max(start_date, date(1970, 1, 2)) - timedelta(days=1))]
    if end_date is not None and end_date < date.today():
        criteria += ["BEFORE", _imap_date(max(end_date, date(1970, 1, 2)) + timedelta(days=2))]
    return criteria or ["ALL"]


def _search_headers(client: imaplib.IMAP4_SSL, uids: list[int]) -> dict[int, _SearchHeader]:
    """여러 메일의 보낸 사람, 제목, 메일함에 들어온 날짜(한국 시간)를 한 번에 가져옵니다."""
    status, fetched = client.uid(
        "fetch",
        ",".join(str(uid) for uid in uids),
        "(INTERNALDATE BODY.PEEK[HEADER.FIELDS (FROM SUBJECT)])",
    )
    # UID와 날짜는 서버에 따라 머리글 앞이나 뒤에 옵니다. 뒤에 온 조각은 바로 앞 메일의 것입니다.
    rows: list[tuple[bytes, bytes]] = []
    for part in fetched or []:
        if isinstance(part, tuple) and len(part) >= 2:
            rows.append((bytes(part[0]), bytes(part[1])))
        elif isinstance(part, (bytes, bytearray)) and rows:
            meta, raw = rows[-1]
            rows[-1] = (meta + b" " + bytes(part), raw)
    headers: dict[int, _SearchHeader] = {}
    for meta, raw in rows:
        match = _FETCH_UID.search(meta)
        if match is None:
            continue
        msg = email.message_from_bytes(raw)
        moment = imaplib.Internaldate2tuple(meta)
        headers[int(match.group(1))] = _SearchHeader(
            sender=_decode_header_value(msg.get("From")),
            subject=_decode_header_value(msg.get("Subject")),
            received=date(*moment[:3]) if moment else None,
        )
    if status != "OK" or not headers:
        raise HttpError(502, "메일을 검색하지 못했습니다.")
    return headers


def _search_key(value: str) -> str:
    return _normalized(unicodedata.normalize("NFC", value))


def search_messages(
    username: str,
    password: str,
    server: MailServer,
    *,
    folder: str = "INBOX",
    sender: str = "",
    subject: str = "",
    start_date: date | None = None,
    end_date: date | None = None,
    before_uid: int | None = None,
    limit: int = 20,
) -> dict[str, Any]:
    """보낸 사람·제목·기간이 모두 맞는 메일을 최근 순으로 찾습니다.

    한글 조건을 받지 않는 메일 서버가 있어 서버에는 날짜만 맡기고, 보낸 사람과 제목은 머리글을 풀어 직접 비교합니다.
    다 보지 못하고 멈추면 next_before_uid에 이어서 찾을 위치를 넣습니다. None이면 끝까지 본 것입니다.
    """
    limit = max(1, min(int(limit or 20), 50))
    wanted_sender = _search_key(sender)
    wanted_subject = _search_key(subject)

    def matches(header: _SearchHeader | None) -> bool:
        if header is None:
            return False
        if header.received is not None:
            if start_date is not None and header.received < start_date:
                return False
            if end_date is not None and header.received > end_date:
                return False
        return wanted_sender in _search_key(header.sender) and wanted_subject in _search_key(header.subject)

    client = _imap_login(username, password, server)
    try:
        _open_folder(client, folder)
        status, data = client.uid("search", None, *_date_criteria(start_date, end_date))
        if status != "OK":
            raise HttpError(502, "메일을 검색하지 못했습니다.")
        uids = sorted((int(uid) for uid in _uid_tokens(data)), reverse=True)
        if before_uid is not None:
            uids = [uid for uid in uids if uid < before_uid]
        found: list[int] = []
        seen = 0
        deadline = time.monotonic() + _SEARCH_SECONDS
        while seen < min(len(uids), _SEARCH_SCAN_LIMIT) and len(found) < limit:
            if seen and time.monotonic() > deadline:
                break
            batch = uids[seen : seen + _SEARCH_BATCH]
            headers = _search_headers(client, batch)
            for uid in batch:
                seen += 1
                if matches(headers.get(uid)):
                    found.append(uid)
                    if len(found) == limit:
                        break
        return {
            "items": _summaries(client, [str(uid).encode("ascii") for uid in found], folder),
            "next_before_uid": uids[seen - 1] if seen < len(uids) else None,
        }
    except (imaplib.IMAP4.error, OSError) as exc:
        raise HttpError(502, "메일을 검색하지 못했습니다.") from exc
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


@dataclass(frozen=True)
class _SentCopy:
    saved: bool
    folder: str = ""
    error: str = ""


def _already_saved(client: imaplib.IMAP4_SSL, mailbox: str | bytes, message_id: str) -> bool:
    """메일 서버가 SMTP 발송분을 스스로 저장했는지 봅니다. 검색을 못 하는 서버면 저장 안 된 것으로 봅니다."""
    try:
        status, _ = client.select(mailbox, readonly=True)
        if status != "OK":
            return False
        status, found = client.uid("search", None, "HEADER", "Message-ID", f'"{message_id}"')
    except imaplib.IMAP4.abort:
        raise
    except imaplib.IMAP4.error:
        return False
    return status == "OK" and bool(_uid_tokens(found))


def _append(client: imaplib.IMAP4_SSL, mailbox: str | bytes, raw: bytes) -> bool:
    try:
        status, _ = client.append(mailbox, "(\\Seen)", imaplib.Time2Internaldate(time.time()), raw)
    except imaplib.IMAP4.abort:
        raise
    except imaplib.IMAP4.error:
        return False
    return status == "OK"


def _save_to_sent(
    username: str, password: str, server: MailServer, message: EmailMessage, bcc: list[str]
) -> _SentCopy:
    """보낸 메일을 보낸편지함에 넣습니다. 이미 나간 메일이라 실패해도 오류를 내지 않고 사유만 돌려줍니다.

    첫 후보 폴더가 열리지 않거나 저장을 거절하면 다음 후보에 넣어 봅니다.
    """
    client: imaplib.IMAP4_SSL | None = None
    try:
        client = _imap_login(username, password, server)
        boxes = _list_mailboxes(client)
        candidates = _sent_candidates(boxes)
        if not candidates:
            logger.warning(
                "mail sent folder not found provider=%s folders=%s",
                server.provider,
                [box.name for box in boxes],
            )
            return _SentCopy(False, error="보낸편지함을 찾을 수 없습니다.")
        if bcc:
            message["Bcc"] = ", ".join(bcc)
        raw = message.as_bytes(policy=_SEND_POLICY.clone(linesep="\r\n"))
        message_id = str(message["Message-ID"])
        for box in candidates:
            for mailbox in box.args:
                if _already_saved(client, mailbox, message_id) or _append(client, mailbox, raw):
                    return _SentCopy(True, folder=box.name)
        logger.warning(
            "mail sent copy refused provider=%s candidates=%s folders=%s",
            server.provider,
            [box.name for box in candidates],
            [box.name for box in boxes],
        )
        return _SentCopy(False, error="메일 서버가 보낸편지함 저장을 거절했습니다.")
    except HttpError as exc:
        logger.warning("mail sent copy failed provider=%s reason=%s", server.provider, exc.message)
        return _SentCopy(False, error=str(exc.message))
    except Exception:
        logger.warning("mail sent copy failed provider=%s", server.provider, exc_info=True)
        return _SentCopy(False, error="보낸편지함에 저장하지 못했습니다.")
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
    from_address: str = "",
    from_name: str = "",
) -> dict[str, Any]:
    """from_address를 비우면 로그인 아이디가 보내는 주소입니다. 도메인 메일은 둘이 다를 수 있습니다."""
    recipients = [item.strip() for item in (to or []) if item and item.strip()]
    if not recipients:
        raise HttpError(400, "받는 사람이 필요합니다.")
    cc_list = [item.strip() for item in (cc or []) if item and item.strip()]
    bcc_list = [item.strip() for item in (bcc or []) if item and item.strip()]
    subject_text = (subject or "").strip()
    if not subject_text:
        raise HttpError(400, "제목이 필요합니다.")
    body_text = body or ""
    from_addr = from_address or (username if "@" in username else f"{username}@{server.default_domain}")
    message = EmailMessage(policy=_SEND_POLICY)
    message["From"] = Address(display_name=from_name, addr_spec=from_addr) if from_name else from_addr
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
    copy = _save_to_sent(username, password, server, message, bcc_list)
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
        "saved_to_sent": copy.saved,
        "sent_folder": copy.folder,
        "sent_error": copy.error,
    }
