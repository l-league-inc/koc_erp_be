from collections.abc import Callable
from typing import Any
from urllib.parse import quote

from asgiref.sync import sync_to_async
from django.http import HttpResponse
from ninja import Router
from ninja.errors import HttpError

from api.security import jwt_auth
from estimate.pdf import PDF_MIME
from estimate.service import DOCX_MIME
from repair import service
from repair.errors import RepairError
from repair.models import RepairStatement
from repair.schema import (
    RepairInstructionSchema,
    RepairIssueSchema,
    RepairPdfSchema,
    RepairPreviewRequest,
    RepairPreviewSchema,
    RepairSendResultSchema,
    RepairSendSchema,
    RepairStatementListSchema,
    RepairStatementSchema,
    StockShortageSchema,
)
from repair.stock import StockShortage
from workspace.utils import activity_source

router = Router(tags=["Repair"])


@router.post(
    "/documents/json",
    summary="[C] 수리내역서 미리보기",
    description=(
        "양식에 값을 넣은 docx와 품목별 현재고, 차감 수량, 부족 수량을 돌려줍니다. "
        "재고를 바꾸지 않고 저장하지 않습니다. 문서번호 칸은 '발급 시 부여'입니다."
    ),
    response=RepairPreviewSchema,
    auth=jwt_auth,
)
async def preview_api(request, payload: RepairPreviewRequest):
    return await _run(service.preview, request.auth, payload.workspace_id, payload.draft)


@router.post(
    "/documents/from-instruction/json",
    summary="[C] 지시로 수리내역서 미리보기",
    description=(
        "자연어 지시를 초안으로 바꿔 미리보기를 돌려줍니다. 말하지 않은 값은 만들지 않습니다. "
        "재고를 바꾸지 않고 저장하지 않습니다."
    ),
    response=RepairPreviewSchema,
    auth=jwt_auth,
)
async def preview_from_instruction_api(request, payload: RepairInstructionSchema):
    return await _run(
        service.preview_from_instruction,
        request.auth,
        payload.workspace_id,
        payload.instruction,
        payload.model,
    )


@router.post(
    "/statements",
    summary="[C] 수리내역서 발급",
    description=(
        "문서번호를 붙여 발급하고 '교체' 부품을 재고에서 뺍니다. '수정' 부품은 빼지 않습니다. "
        "재고가 부족하면 아무것도 저장하지 않고 409와 shortages를 돌려줍니다. "
        "사용자가 확인한 뒤 allow_shortage를 true로 다시 보내면 0까지만 빼고 발급합니다."
    ),
    response={200: RepairStatementSchema, 409: StockShortageSchema},
    auth=jwt_auth,
)
async def issue_api(request, payload: RepairIssueSchema):
    return await _run(_issue, request.auth, payload, activity_source(request))


@router.get(
    "/statements",
    summary="[C] 수리내역서 목록",
    description="최근 발급 순입니다. page_size는 100까지입니다.",
    response=RepairStatementListSchema,
    auth=jwt_auth,
)
async def list_api(request, workspace_id: int, page: int = 1, page_size: int = 20):
    return await _run(service.list_statements, request.auth, workspace_id, page, page_size)


@router.get(
    "/statements/{statement_id}",
    summary="[C] 수리내역서 상세",
    response=RepairStatementSchema,
    auth=jwt_auth,
)
async def detail_api(request, statement_id: int):
    return await _run(service.get_statement, request.auth, statement_id)


@router.get("/statements/{statement_id}/docx", summary="[C] 수리내역서 docx 다운로드", auth=jwt_auth)
async def docx_api(request, statement_id: int):
    filename, content = await _run(service.issued_docx, request.auth, statement_id)
    return _file_response(filename, content, DOCX_MIME)


@router.get("/statements/{statement_id}/pdf", summary="[C] 수리내역서 PDF 다운로드", auth=jwt_auth)
async def pdf_api(request, statement_id: int):
    filename, content = await _run(service.issued_pdf, request.auth, statement_id)
    return _file_response(filename, content, PDF_MIME)


@router.get(
    "/statements/{statement_id}/pdf/json",
    summary="[C] 수리내역서 PDF JSON",
    description="발급한 수리내역서의 파일명과 pdf base64입니다.",
    response=RepairPdfSchema,
    auth=jwt_auth,
)
async def pdf_json_api(request, statement_id: int):
    return await _run(service.pdf_payload, request.auth, statement_id)


@router.post(
    "/statements/{statement_id}/cancel",
    summary="[C] 수리내역서 발급 취소",
    description="발급한 사람이나 관리자가 취소합니다. 발급할 때 실제로 뺀 수량을 재고에 되돌립니다.",
    response=RepairStatementSchema,
    auth=jwt_auth,
)
async def cancel_api(request, statement_id: int):
    return await _run(_cancel, request.auth, statement_id, activity_source(request))


@router.post(
    "/statements/{statement_id}/send",
    summary="[C] 수리내역서 메일 발송",
    description="발급한 수리내역서 PDF를 본인 메일 계정이나 회사 대표 메일(send_as=representative)로 보냅니다.",
    response=RepairSendResultSchema,
    auth=jwt_auth,
)
async def send_api(request, statement_id: int, payload: RepairSendSchema):
    return await _run(service.send_statement, request.auth, statement_id, payload)


def _issue(user, payload: RepairIssueSchema, source: str) -> Any:
    try:
        statement = service.issue(user, payload, source)
    except StockShortage as exc:
        return 409, {"detail": str(exc), "shortages": [line.as_dict() for line in exc.lines]}
    return service.get_statement(user, statement.id)


def _cancel(user, statement_id: int, source: str) -> RepairStatement:
    service.cancel(user, statement_id, source)
    return service.get_statement(user, statement_id)


async def _run(func: Callable[..., Any], *args: Any) -> Any:
    try:
        return await sync_to_async(func)(*args)
    except RepairError as exc:
        raise HttpError(400, str(exc)) from None


def _file_response(filename: str, content: bytes, content_type: str) -> HttpResponse:
    response = HttpResponse(content, content_type=content_type)
    response["Content-Disposition"] = f"attachment; filename*=UTF-8''{quote(filename)}"
    return response
