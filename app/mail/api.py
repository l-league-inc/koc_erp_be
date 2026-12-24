from datetime import date
from typing import Any

from asgiref.sync import sync_to_async
from django.http import HttpResponse
from ninja import File, Form, Query, Router, UploadedFile
from ninja.errors import ValidationError
from pydantic import ValidationError as PydanticValidationError

from api.security import jwt_auth
from mail import representative, service, uploads
from mail.attachments import read_uploads
from mail.downloads import content_disposition, create_attachment_link
from mail.reply import draft_reply
from mail.schema import (
    MailAccountResponseSchema,
    MailAccountUpsertSchema,
    MailAttachmentLinkSchema,
    MailFolderSchema,
    MailNotifySchema,
    MailMessageDetailSchema,
    MailMessageListItemSchema,
    MailReplyDraftRequestSchema,
    MailReplyDraftSchema,
    MailSearchResponseSchema,
    MailSendResponseSchema,
    MailSendSchema,
    MailUploadLinkSchema,
    MailUploadSchema,
    RepresentativeMailAccountSaveSchema,
    RepresentativeMailAccountSchema,
)
from workspace.utils import is_mcp_request

router = Router(tags=["Mail"])
# 로그인 없이 업로드 링크의 서명으로 여는 경로입니다. /api/v1/mail-link에 붙습니다.
link_router = Router(tags=["Mail"])


@router.get(
    "/account",
    summary="[C] 메일 계정 조회",
    description=(
        "연결된 Daum 또는 Naver 메일 계정 상태를 조회합니다. 앱 비밀번호는 반환하지 않습니다. "
        "representatives는 내가 보낼 수 있는 회사 대표 메일입니다."
    ),
    response=MailAccountResponseSchema,
    auth=jwt_auth,
)
async def get_account_api(request):
    return await sync_to_async(service.get_account)(request.auth)


@router.put(
    "/account",
    summary="[C] 메일 계정 등록",
    description="Daum 또는 Naver 메일 아이디와 앱 비밀번호를 저장하고 IMAP/SMTP 연결을 확인합니다. provider는 daum 또는 naver이고, 없으면 daum입니다.",
    response=MailAccountResponseSchema,
    auth=jwt_auth,
)
async def upsert_account_api(request, payload: MailAccountUpsertSchema):
    return await sync_to_async(service.upsert_account)(
        request.auth,
        payload.username,
        payload.app_password,
        payload.provider,
    )


@router.put(
    "/account/notify",
    summary="[C] 메일 알림 범위",
    description="받을 중요도입니다. urgent, normal, low 중 하나 이상입니다. 비우면 400입니다.",
    response=MailAccountResponseSchema,
    auth=jwt_auth,
)
async def update_notify_api(request, payload: MailNotifySchema):
    return await sync_to_async(service.update_notify_importances)(
        request.auth,
        payload.importances,
    )


@router.delete(
    "/account",
    summary="[C] 메일 계정 삭제",
    description="연결된 메일 계정을 제거합니다.",
    response={204: None},
    auth=jwt_auth,
)
async def delete_account_api(request):
    await sync_to_async(service.delete_account)(request.auth)
    return 204, None


@router.get(
    "/representative",
    summary="[C] 대표 메일 설정 조회",
    description="워크스페이스의 회사 대표 메일입니다. 등록하지 않았으면 null입니다. 소유자·관리자만 봅니다.",
    response=RepresentativeMailAccountSchema | None,
    auth=jwt_auth,
)
async def get_representative_api(request, workspace_id: int):
    return await sync_to_async(representative.get_account)(request.auth, workspace_id)


@router.put(
    "/representative",
    summary="[C] 대표 메일 등록·수정",
    description=(
        "회사 대표 메일과 발송 권한을 저장합니다. 소유자·관리자만 합니다. "
        "앱 비밀번호를 넣으면 IMAP과 SMTP 연결을 확인한 뒤 저장하고, 실패하면 이전 설정을 그대로 둡니다."
    ),
    response=RepresentativeMailAccountSchema,
    auth=jwt_auth,
)
async def save_representative_api(request, workspace_id: int, payload: RepresentativeMailAccountSaveSchema):
    return await sync_to_async(representative.save_account)(request.auth, workspace_id, payload.model_dump())


@router.delete(
    "/representative",
    summary="[C] 대표 메일 삭제",
    description="대표 메일 연결과 저장된 비밀번호를 지웁니다. 발송 이력은 남습니다. 소유자·관리자만 합니다.",
    response={204: None},
    auth=jwt_auth,
)
async def delete_representative_api(request, workspace_id: int):
    await sync_to_async(representative.delete_account)(request.auth, workspace_id)
    return 204, None


@router.get(
    "/messages",
    summary="[C] 메일 목록 조회",
    description=(
        "IMAP으로 메일 목록을 조회합니다. folder는 INBOX가 기본이고, 보낸편지함은 제공자와 상관없이 sent입니다."
    ),
    response=list[MailMessageListItemSchema],
    auth=jwt_auth,
)
async def list_messages_api(
    request,
    folder: str = "INBOX",
    limit: int = 20,
    unread_only: bool = False,
):
    return await sync_to_async(service.list_messages)(
        request.auth,
        folder=folder,
        limit=limit,
        unread_only=unread_only,
    )


@router.get(
    "/search",
    summary="[C] 메일 검색",
    description=(
        "보낸 사람, 제목, 기간으로 메일을 찾습니다. 조건은 하나 이상이고 모두 맞는 메일만 최근 순으로 돌려줍니다. "
        "대소문자와 띄어쓰기는 구분하지 않습니다. 한 번에 최근 2,000통까지 확인하고, "
        "더 볼 메일이 남으면 next_before_uid가 있습니다. 같은 조건에 before_uid로 넣어 이어서 찾습니다."
    ),
    response=MailSearchResponseSchema,
    auth=jwt_auth,
)
async def search_messages_api(
    request,
    sender: str = Query("", max_length=200, description="보낸 사람 이름이나 주소의 일부"),
    subject: str = Query("", max_length=200, description="제목의 일부"),
    start_date: date | None = Query(None, description="이 날짜부터(YYYY-MM-DD, 한국 시간). 메일함에 들어온 날짜 기준"),
    end_date: date | None = Query(None, description="이 날짜까지. 그날 온 메일도 포함"),
    folder: str = Query("INBOX", description="찾을 폴더. 보낸편지함은 sent"),
    before_uid: int | None = Query(None, ge=1, description="이어서 찾을 때 앞 응답의 next_before_uid"),
    limit: int = Query(20, description="받을 메일 수. 최대 50"),
):
    return await sync_to_async(service.search_messages)(
        request.auth,
        folder=folder,
        sender=sender,
        subject=subject,
        start_date=start_date,
        end_date=end_date,
        before_uid=before_uid,
        limit=limit,
    )


@router.get(
    "/folders",
    summary="[C] 메일함 폴더 목록",
    description=(
        "메일 서버의 폴더 목록입니다. name을 메일 목록의 folder로 넘기면 그 폴더를 엽니다. "
        "role이 sent인 폴더가 발송 사본을 넣는 보낸편지함이고, folder=sent로 열리는 폴더입니다."
    ),
    response=list[MailFolderSchema],
    auth=jwt_auth,
)
async def list_folders_api(request):
    return await sync_to_async(service.list_folders)(request.auth)


@router.get(
    "/messages/{uid}",
    summary="[C] 메일 상세 조회",
    description=(
        "IMAP으로 메일을 조회합니다. body는 AI용 정리 본문(태그 제거, 2만 자)입니다. "
        "html·text는 전송 인코딩과 문자셋만 풀어 UTF-8로 준 원본이고 자르지 않습니다. "
        "attachments의 part_id로 첨부를 내려받고, inline·content_id로 본문 속 cid: 이미지를 바꿉니다. "
        "MCP 호출에서는 html·text가 빈 문자열입니다."
    ),
    response=MailMessageDetailSchema,
    auth=jwt_auth,
)
async def get_message_api(request, uid: str, folder: str = "INBOX"):
    message = await sync_to_async(service.get_message)(request.auth, uid, folder=folder)
    if is_mcp_request(request):
        message = {**message, "html": "", "text": ""}
    return message


@router.post(
    "/messages/{uid}/reply-draft",
    summary="[C] AI 답장 초안",
    description=(
        "원본 메일로 답장의 받는 사람, Re: 제목, 본문을 만듭니다. 저장하거나 발송하지 않습니다. "
        "받는 사람과 제목은 원본 머리글에서 정하고 본문만 언어 모델이 씁니다. "
        "고친 뒤 in_reply_to와 함께 /send로 보냅니다."
    ),
    response=MailReplyDraftSchema,
    auth=jwt_auth,
)
async def reply_draft_api(request, uid: str, payload: MailReplyDraftRequestSchema):
    return await sync_to_async(draft_reply)(
        request.auth,
        uid,
        folder=payload.folder,
        instruction=payload.instruction,
        reply_all=payload.reply_all,
        model=payload.model,
    )


@router.get(
    "/messages/{uid}/attachments/{part_id}",
    summary="[C] 메일 첨부 내려받기",
    description=(
        "첨부나 본문 속 이미지의 원본 바이트를 돌려줍니다. part_id는 상세 응답 attachments의 값입니다. "
        "Content-Disposition은 filename*=UTF-8''… 형식입니다."
    ),
    auth=jwt_auth,
)
async def get_attachment_api(request, uid: str, part_id: str, folder: str = "INBOX"):
    filename, content_type, payload = await sync_to_async(service.get_attachment)(
        request.auth, uid, part_id, folder=folder
    )
    response = HttpResponse(payload, content_type=content_type)
    response["Content-Disposition"] = content_disposition(filename)
    response["X-Content-Type-Options"] = "nosniff"
    response["Cache-Control"] = "private, max-age=300"
    return response


@router.post(
    "/messages/{uid}/attachments/{part_id}/link",
    summary="[C] 메일 첨부 다운로드 링크",
    description=(
        "첨부 하나를 로그인 없이 받는 30분짜리 링크를 만듭니다. part_id는 메일 상세 attachments의 값이고, "
        "folder는 그 메일을 연 폴더입니다. 파일은 저장소에 복사하지 않고 링크를 열 때 메일함에서 가져옵니다."
    ),
    response=MailAttachmentLinkSchema,
    auth=jwt_auth,
)
async def create_attachment_link_api(request, uid: str, part_id: str, folder: str = "INBOX"):
    return await sync_to_async(create_attachment_link)(request.auth, uid, part_id, folder)


@router.post(
    "/send",
    summary="[C] 메일 작성 발송",
    description=(
        "SMTP로 메일을 발송합니다. attachments로 받은 메일의 첨부(source=mail, uid, folder, part_id)나 "
        "회사 문서함 파일(source=document, workspace_id, file_id)을 붙입니다. "
        "최대 20개, 합계 25MB입니다. 첨부를 하나라도 가져오지 못하면 보내지 않습니다. "
        "답장이면 in_reply_to에 원본 메일의 uid와 folder를 넣습니다. "
        "send_as가 representative면 회사 대표 메일로 보냅니다. 소유자·관리자와 권한을 받은 직원만 됩니다. "
        "보낸 메일은 보낸편지함에 저장하고 결과를 saved_to_sent로 알립니다."
    ),
    response=MailSendResponseSchema,
    auth=jwt_auth,
)
async def send_message_api(request, payload: MailSendSchema):
    return await sync_to_async(_send)(request.auth, payload, [])


@router.post(
    "/upload-link",
    summary="[C] 메일 첨부 업로드 링크",
    description=(
        "PC 파일을 메일에 붙이려고 잠시 올리는 링크를 만듭니다. 문서함에는 저장하지 않습니다. "
        "url은 브라우저로 열어 파일을 고르는 페이지, direct_url은 multipart의 file 하나를 바로 보내는 주소이고 30분 동안 씁니다. "
        "올린 파일은 발송 attachments에 {source: upload, upload_key}로 붙이고, 24시간 뒤 지웁니다."
    ),
    response={201: MailUploadLinkSchema},
    auth=jwt_auth,
)
async def create_upload_link_api(request):
    return 201, await sync_to_async(uploads.create_upload_link)(request.auth)


@router.get(
    "/uploads",
    summary="[C] 메일 첨부로 올린 파일",
    description="업로드 링크로 올린 파일 중 아직 붙일 수 있는 것입니다. 본인이 만든 링크의 upload_key만 보입니다.",
    response=list[MailUploadSchema],
    auth=jwt_auth,
)
async def list_uploads_api(request, upload_key: str):
    return await sync_to_async(uploads.list_uploads)(request.auth, upload_key)


@router.post(
    "/send/files",
    summary="[C] 메일 작성 발송(파일 올리기)",
    description=(
        "PC에서 고른 파일을 붙여 발송합니다. multipart/form-data이고 payload는 /send 요청과 같은 JSON 문자열, "
        "files는 파일입니다. payload의 attachments와 함께 쓸 수 있고 합쳐서 최대 20개, 25MB입니다. "
        "올린 파일은 저장하지 않습니다."
    ),
    response=MailSendResponseSchema,
    auth=jwt_auth,
)
async def send_message_with_files_api(
    request,
    payload: str = Form(...),
    files: list[UploadedFile] = File(...),
):
    try:
        data = MailSendSchema.model_validate_json(payload)
    except PydanticValidationError as exc:
        raise ValidationError(
            exc.errors(include_url=False, include_context=False, include_input=False)
        ) from None
    return await sync_to_async(_send)(request.auth, data, files)


def _send(user, payload: MailSendSchema, uploads: list[UploadedFile]) -> dict[str, Any]:
    return service.send_message(
        user,
        to=payload.to,
        subject=payload.subject,
        body=payload.body,
        cc=payload.cc,
        bcc=payload.bcc,
        attachments=read_uploads(uploads),
        attachment_refs=[item.model_dump() for item in payload.attachments],
        in_reply_to=payload.in_reply_to.model_dump() if payload.in_reply_to else None,
        send_as=payload.send_as,
        workspace_id=payload.workspace_id,
    )


@link_router.post(
    "/{token}/file",
    summary="[C] 메일 첨부 업로드 링크로 파일 올리기",
    description=(
        "multipart의 file 하나를 메일 첨부용으로 잠시 저장합니다. 로그인 대신 링크의 서명을 확인합니다. "
        "한 링크로 20개, 합계 25MB까지이고 문서함에는 저장하지 않습니다."
    ),
    response={201: MailUploadSchema},
    auth=None,
)
async def save_link_file_api(request, token: str, file: UploadedFile = File(...)):
    return 201, await sync_to_async(uploads.save_link_file)(token, file)


@link_router.get(
    "/{token}/files",
    summary="[C] 메일 첨부 업로드 링크로 올린 파일",
    description="업로드 페이지가 이미 올린 파일을 보여 줄 때 씁니다. 로그인 대신 링크의 서명을 확인합니다.",
    response=list[MailUploadSchema],
    auth=None,
)
async def list_link_files_api(request, token: str):
    return await sync_to_async(uploads.link_uploads)(token)
