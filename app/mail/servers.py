"""Daum·Naver 메일 서버 주소와, 대표 메일에 쓰는 도메인 메일 서버입니다."""

from __future__ import annotations

import ipaddress
import re
import socket
from dataclasses import dataclass

from ninja.errors import HttpError


@dataclass(frozen=True)
class MailServer:
    provider: str
    imap_host: str
    imap_port: int
    smtp_host: str
    smtp_port: int
    smtp_mode: str
    smtp_ssl_port: int | None
    default_domain: str


DAUM = MailServer(
    provider="daum",
    imap_host="imap.daum.net",
    imap_port=993,
    smtp_host="smtp.daum.net",
    smtp_port=465,
    smtp_mode="ssl",
    smtp_ssl_port=None,
    default_domain="daum.net",
)
NAVER = MailServer(
    provider="naver",
    imap_host="imap.naver.com",
    imap_port=993,
    smtp_host="smtp.naver.com",
    smtp_port=587,
    smtp_mode="starttls",
    smtp_ssl_port=465,
    default_domain="naver.com",
)

_BY_PROVIDER = {DAUM.provider: DAUM, NAVER.provider: NAVER}

CUSTOM_PROVIDER = "custom"
# 465는 처음부터 SSL, 587은 STARTTLS입니다. 암호화하지 않는 25번은 받지 않습니다.
SMTP_MODES = {465: "ssl", 587: "starttls"}
_HOST = re.compile(r"^(?=.{4,253}$)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z][a-z0-9-]{1,62}$")


def get_server(provider: str) -> MailServer | None:
    return _BY_PROVIDER.get((provider or "").strip().lower())


def assert_public_host(host: str) -> None:
    """관리자가 적은 주소로 서버가 내부망(DB, Redis, 클라우드 메타데이터)에 접속하지 않게 합니다."""
    if not _HOST.match(host):
        raise HttpError(400, "메일 서버 주소가 올바르지 않습니다. 예: smtp.example.com")
    try:
        found = {info[4][0] for info in socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)}
    except OSError as exc:
        raise HttpError(400, f"메일 서버 주소를 찾을 수 없습니다: {host}") from exc
    if not all(ipaddress.ip_address(address.split("%", 1)[0]).is_global for address in found):
        raise HttpError(400, f"사용할 수 없는 메일 서버 주소입니다: {host}")


def custom_server(smtp_host: str, smtp_port: int, imap_host: str, domain: str) -> MailServer:
    """회사 도메인 메일 서버입니다. 접속하기 전마다 주소를 다시 확인합니다."""
    if smtp_port not in SMTP_MODES:
        raise HttpError(400, "SMTP 포트는 465(SSL) 또는 587(STARTTLS)입니다.")
    for host in (smtp_host, imap_host):
        assert_public_host(host)
    return MailServer(
        provider=CUSTOM_PROVIDER,
        imap_host=imap_host,
        imap_port=993,
        smtp_host=smtp_host,
        smtp_port=smtp_port,
        smtp_mode=SMTP_MODES[smtp_port],
        smtp_ssl_port=None,
        default_domain=domain,
    )
