"""ChatGPT·Claude 대화에 보여 줄 다운로드 링크입니다.

ChatGPT는 링크에 utm_source를 붙이고 긴 주소를 옮기다 글자를 바꿉니다. S3 서명은 주소가 조금만 달라도 깨지므로
대화에는 짧은 서버 주소를 주고, 여는 순간 S3 주소를 만들어 넘깁니다.
"""

from django.conf import settings
from django.core import signing
from django.urls import reverse

from document.models import DocumentDownload
from document.storage import presign_get, transfer_timing
from document.uploads import LINK_EXPIRES, active_link_user, load_link_token
from document.utils import get_visible_file

_DOWNLOAD_SALT = "document.download-link"


def create_download_link(user, workspace_id: int, file_id: int) -> dict:
    file = get_visible_file(user, workspace_id, file_id)
    token = signing.dumps(
        {"user": user.id, "workspace": workspace_id, "file": file.id}, salt=_DOWNLOAD_SALT
    )
    # 콜론은 주소를 옮기는 앱이 %3A로 바꿀 수 있어 점으로 씁니다. 서명 토큰에는 점이 없습니다.
    path = reverse("media-download", args=[token.replace(":", ".")])
    DocumentDownload.objects.create(file=file, user=user, source=DocumentDownload.Source.MCP)
    _expires, estimated = transfer_timing(file.size)
    return {
        "url": f"{settings.BASE_URL.rstrip('/')}{path}",
        "expires_in": LINK_EXPIRES,
        "estimated_seconds": estimated,
    }


def open_download_link(token: str) -> str:
    """링크를 열 때마다 계정 상태와 문서 권한을 다시 확인하고 S3 주소를 만듭니다."""
    data = load_link_token(token.replace(".", ":"), _DOWNLOAD_SALT, LINK_EXPIRES)
    user = active_link_user(data["user"])
    file = get_visible_file(user, data["workspace"], data["file"])
    expires, _estimated = transfer_timing(file.size)
    return presign_get(file.object_key, file.original_filename, expires)
