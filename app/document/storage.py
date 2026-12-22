import math
import os
import re
import tempfile

from boto3.exceptions import S3UploadFailedError
from botocore.exceptions import BotoCoreError, ClientError
from django.conf import settings
from ninja.errors import HttpError

from config.aws import get_s3_client
from document.names import is_windows_name

MAX_DOCUMENT_BYTES = 1024 * 1024 * 1024
PRESIGN_EXPIRES = 300
# 안내는 초당 1.25MB(10Mbps)입니다. 주소는 초당 0.25MB(2Mbps)에도 끝나게 5분에서 2시간까지 둡니다.
GUIDE_BYTES_PER_SECOND = 1_250_000
SLOW_BYTES_PER_SECOND = 250_000
MAX_TRANSFER_EXPIRES = 2 * 60 * 60

_FILENAME_SAFE = re.compile(r"[^0-9A-Za-z._\-\uac00-\ud7a3]")


def block_file_prefix(workspace_id: int) -> str:
    return (
        f"{settings.SERVICE_NAME.lower()}/block-files/"
        f"{settings.DJANGO_ENV_NAME}/{workspace_id}/"
    )


def build_block_object_key(workspace_id: int, file_name: str) -> str:
    import uuid

    return f"{block_file_prefix(workspace_id)}{uuid.uuid4().hex}/{safe_filename(file_name)}"


def assert_block_object_key(workspace_id: int, object_key: str) -> None:
    prefix = block_file_prefix(workspace_id)
    if not object_key or not object_key.startswith(prefix) or ".." in object_key:
        raise HttpError(400, "이미지 저장 경로가 올바르지 않습니다.")


def document_prefix(workspace_id: int) -> str:
    return (
        f"{settings.SERVICE_NAME.lower()}/documents/"
        f"{settings.DJANGO_ENV_NAME}/{workspace_id}/"
    )


def display_filename(file_name: str) -> str:
    base = os.path.basename((file_name or "").replace("\\", "/")).strip()
    if not base or base in {".", ".."}:
        raise HttpError(400, "파일 이름이 필요합니다.")
    if len(base) > 255:
        raise HttpError(400, "파일 이름은 255자를 넘길 수 없습니다.")
    if not is_windows_name(base):
        raise HttpError(400, "파일 이름이 올바르지 않습니다.")
    return base


def safe_filename(file_name: str) -> str:
    base = display_filename(file_name).replace(" ", "_")
    cleaned = _FILENAME_SAFE.sub("_", base).strip("._") or "file"
    return cleaned[:180]


def build_object_key(workspace_id: int, file_name: str) -> str:
    import uuid

    return f"{document_prefix(workspace_id)}{uuid.uuid4().hex}/{safe_filename(file_name)}"


def assert_object_key(workspace_id: int, object_key: str) -> None:
    prefix = document_prefix(workspace_id)
    if not object_key or not object_key.startswith(prefix) or ".." in object_key:
        raise HttpError(400, "문서 저장 경로가 올바르지 않습니다.")


def clean_content_hash(value: str | None, *, required: bool = False) -> str:
    cleaned = (value or "").strip().lower()
    if not cleaned:
        if required:
            raise HttpError(400, "파일 해시가 필요합니다.")
        return ""
    if len(cleaned) != 64 or any(char not in "0123456789abcdef" for char in cleaned):
        raise HttpError(400, "파일 해시가 올바르지 않습니다.")
    return cleaned


def transfer_timing(size: int) -> tuple[int, int]:
    estimated = max(1, math.ceil(size / GUIDE_BYTES_PER_SECOND))
    expires = max(
        PRESIGN_EXPIRES,
        min(MAX_TRANSFER_EXPIRES, math.ceil(size / SLOW_BYTES_PER_SECOND) + 60),
    )
    return expires, estimated


def assert_size(size: int) -> None:
    if size < 1 or size > MAX_DOCUMENT_BYTES:
        raise HttpError(400, "파일 크기는 1바이트 이상 1GB 이하여야 합니다.")


def clean_content_type(value: str) -> str:
    cleaned = (value or "application/octet-stream").split(";", 1)[0].strip().lower()
    if not cleaned or len(cleaned) > 100 or " " in cleaned:
        raise HttpError(400, "콘텐츠 타입이 올바르지 않습니다.")
    return cleaned


def _bucket() -> str:
    bucket = getattr(settings, "AWS_UPLOAD_BUCKET", "") or ""
    if not bucket:
        raise HttpError(503, "문서 저장소가 설정되지 않았습니다.")
    return bucket


def presign_put(object_key: str, content_type: str, expires_in: int = PRESIGN_EXPIRES) -> str:
    try:
        return get_s3_client().generate_presigned_url(
            "put_object",
            Params={
                "Bucket": _bucket(),
                "Key": object_key,
                "ContentType": content_type,
            },
            ExpiresIn=expires_in,
        )
    except HttpError:
        raise
    except Exception:
        raise HttpError(502, "저장소 URL을 만들지 못했습니다.") from None


def presign_get(object_key: str, filename: str, expires_in: int = PRESIGN_EXPIRES) -> str:
    from urllib.parse import quote

    safe = filename.replace('"', "").replace("\r", "").replace("\n", "")
    disposition = f"attachment; filename*=UTF-8''{quote(safe)}"
    try:
        return get_s3_client().generate_presigned_url(
            "get_object",
            Params={
                "Bucket": _bucket(),
                "Key": object_key,
                "ResponseContentDisposition": disposition,
            },
            ExpiresIn=expires_in,
        )
    except HttpError:
        raise
    except Exception:
        raise HttpError(502, "저장소 URL을 만들지 못했습니다.") from None


def assert_uploaded(workspace_id: int, object_key: str, size: int) -> None:
    """등록하기 전에 저장소에 같은 크기의 파일이 있는지 확인합니다."""
    assert_object_key(workspace_id, object_key)
    try:
        head = get_s3_client().head_object(Bucket=_bucket(), Key=object_key)
    except ClientError as exc:
        if exc.response.get("Error", {}).get("Code") in {"404", "NoSuchKey", "NotFound"}:
            raise HttpError(
                400, "저장소에 올린 파일이 없습니다. upload_url에 먼저 올린 뒤 등록합니다."
            ) from None
        raise HttpError(502, "저장소에서 파일을 확인하지 못했습니다.") from None
    except BotoCoreError:
        raise HttpError(502, "저장소에서 파일을 확인하지 못했습니다.") from None
    if head["ContentLength"] != size:
        raise HttpError(400, "올린 파일의 크기가 요청한 크기와 다릅니다.")


def upload_from_path(path: str, object_key: str, content_type: str) -> None:
    try:
        get_s3_client().upload_file(
            path, _bucket(), object_key, ExtraArgs={"ContentType": content_type}
        )
    except (BotoCoreError, ClientError, S3UploadFailedError):
        raise HttpError(502, "저장소에 파일을 올리지 못했습니다.") from None


def upload_bytes(content: bytes, object_key: str, content_type: str) -> None:
    try:
        get_s3_client().put_object(
            Bucket=_bucket(), Key=object_key, Body=content, ContentType=content_type
        )
    except (BotoCoreError, ClientError):
        raise HttpError(502, "저장소에 파일을 올리지 못했습니다.") from None


def delete_object(object_key: str) -> None:
    """저장소의 파일 하나를 지웁니다. 없는 파일을 지워도 오류가 아닙니다."""
    try:
        get_s3_client().delete_object(Bucket=_bucket(), Key=object_key)
    except (BotoCoreError, ClientError):
        raise HttpError(502, "저장소에서 파일을 지우지 못했습니다.") from None


def download_to_temp(object_key: str, suffix: str) -> str:
    handle = tempfile.NamedTemporaryFile(delete=False, suffix=suffix[:16])
    path = handle.name
    handle.close()
    try:
        get_s3_client().download_file(_bucket(), object_key, path)
    except HttpError:
        if os.path.exists(path):
            os.remove(path)
        raise
    except Exception:
        if os.path.exists(path):
            os.remove(path)
        raise
    return path
