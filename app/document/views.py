import secrets
from typing import Any

from django.http import HttpRequest, HttpResponse, HttpResponseRedirect
from django.shortcuts import render
from django.views.decorators.http import require_GET
from ninja.errors import HttpError

from document.downloads import open_download_link
from document.storage import MAX_DOCUMENT_BYTES
from document.uploads import folder_label, open_upload_link


def _private(response: HttpResponse) -> HttpResponse:
    """주소 자체가 권한이므로 저장되거나 다른 사이트로 새지 않게 합니다."""
    response["Cache-Control"] = "no-store"
    response["Referrer-Policy"] = "no-referrer"
    return response


def _page(request: HttpRequest, context: dict[str, Any], status: int = 200) -> HttpResponse:
    nonce = secrets.token_urlsafe(16)
    response = render(
        request, "document/media_upload.html", {**context, "nonce": nonce}, status=status
    )
    response["X-Frame-Options"] = "DENY"
    response["Content-Security-Policy"] = (
        f"default-src 'none'; script-src 'nonce-{nonce}'; style-src 'nonce-{nonce}'; "
        "img-src data:; connect-src 'self' https://*.amazonaws.com; "
        "base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
    )
    return _private(response)


@require_GET
def media_upload_page(request: HttpRequest, token: str) -> HttpResponse:
    """ChatGPT·Claude에서 받은 링크로 여는 파일 올리기 화면입니다."""
    try:
        link = open_upload_link(token)
        context = {
            "location": folder_label(link.folder),
            "shared": link.folder.space.kind == "shared",
            "account": link.user.name or link.user.email,
            "config": {
                "folderUrl": f"/api/v1/document-link/{token}/folder",
                "ticketUrl": f"/api/v1/document-link/{token}/ticket",
                "completeUrl": "/api/v1/document-link/complete",
                "maxBytes": MAX_DOCUMENT_BYTES,
            },
        }
    except HttpError as exc:
        return _page(request, {"error": str(exc)}, exc.status_code)
    return _page(request, context)


@require_GET
def media_download(request: HttpRequest, token: str) -> HttpResponse:
    """ChatGPT·Claude에서 받은 링크를 여는 순간 S3 주소로 넘깁니다. 뒤에 붙은 쿼리는 무시합니다."""
    try:
        url = open_download_link(token)
    except HttpError as exc:
        return _page(request, {"error": str(exc)}, exc.status_code)
    return _private(HttpResponseRedirect(url))
