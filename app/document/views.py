import secrets

from django.http import HttpRequest, HttpResponse
from django.shortcuts import render
from django.views.decorators.http import require_GET
from ninja.errors import HttpError

from document.storage import MAX_DOCUMENT_BYTES
from document.uploads import folder_label, open_upload_link


@require_GET
def media_upload_page(request: HttpRequest, token: str) -> HttpResponse:
    """ChatGPT·Claude에서 받은 링크로 여는 파일 올리기 화면입니다."""
    nonce = secrets.token_urlsafe(16)
    status = 200
    try:
        link = open_upload_link(token)
        context = {
            "nonce": nonce,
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
        status = exc.status_code
        context = {"nonce": nonce, "error": str(exc)}
    response = render(request, "document/media_upload.html", context, status=status)
    # 주소 자체가 권한이므로 저장되거나 다른 사이트로 새지 않게 합니다.
    response["Cache-Control"] = "no-store"
    response["Referrer-Policy"] = "no-referrer"
    response["X-Frame-Options"] = "DENY"
    response["Content-Security-Policy"] = (
        f"default-src 'none'; script-src 'nonce-{nonce}'; style-src 'nonce-{nonce}'; "
        "img-src data:; connect-src 'self' https://*.amazonaws.com; "
        "base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
    )
    return response
