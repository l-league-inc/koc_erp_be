"""메일 첨부용 PC 파일을 올리는 화면입니다. 로그인 대신 링크의 서명을 확인합니다."""

import secrets
from typing import Any

from django.http import HttpRequest, HttpResponse
from django.shortcuts import render
from django.views.decorators.http import require_GET
from ninja.errors import HttpError

from mail.attachments import MAX_ATTACHMENTS, MAX_TOTAL_BYTES
from mail.uploads import KEEP_FOR, open_upload_link


def _page(request: HttpRequest, context: dict[str, Any], status: int = 200) -> HttpResponse:
    nonce = secrets.token_urlsafe(16)
    response = render(request, "mail/mail_upload.html", {**context, "nonce": nonce}, status=status)
    # 주소 자체가 권한이므로 저장되거나 다른 사이트로 새지 않게 합니다.
    response["Cache-Control"] = "no-store"
    response["Referrer-Policy"] = "no-referrer"
    response["X-Frame-Options"] = "DENY"
    response["Content-Security-Policy"] = (
        f"default-src 'none'; script-src 'nonce-{nonce}'; style-src 'nonce-{nonce}'; "
        "img-src data:; connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
    )
    return response


@require_GET
def mail_upload_page(request: HttpRequest, token: str) -> HttpResponse:
    """ChatGPT·Claude에서 받은 링크로 열어 메일에 붙일 PC 파일을 고릅니다."""
    try:
        link = open_upload_link(token)
    except HttpError as exc:
        return _page(request, {"error": str(exc)}, exc.status_code)
    return _page(
        request,
        {
            "account": link.user.name or link.user.email,
            "keep_hours": int(KEEP_FOR.total_seconds() // 3600),
            "config": {
                "fileUrl": f"/api/v1/mail-link/{token}/file",
                "filesUrl": f"/api/v1/mail-link/{token}/files",
                "maxCount": MAX_ATTACHMENTS,
                "maxTotalBytes": MAX_TOTAL_BYTES,
            },
        },
    )
