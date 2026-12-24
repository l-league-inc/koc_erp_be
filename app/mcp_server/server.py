from typing import Any

from mcp.server.mcpserver import MCPServer
from mcp.server.transport_security import TransportSecuritySettings
from mcp_types import ToolAnnotations

from mcp_server.auth import JwtAsgiMiddleware
from mcp_server.catalog import ToolSpec, build_catalog, tool_safety
from mcp_server.executor import AsgiApiTransport, execute_tool


SERVER_INSTRUCTIONS = (
    "KOC ERP 업무 도구입니다. 모든 호출은 연결한 사용자 본인으로 실행되고, 권한은 서버가 매번 다시 확인합니다.\n"
    "시작: workspace_list로 workspace_id를 찾고, database_list의 slug로 데이터베이스를 고른 뒤 record_query로 행을 찾습니다. "
    "오늘 상황은 dashboard_summary, 내 연차는 leave_balance, 결재 대기는 approval_pending입니다.\n"
    "권한: 근태·휴가·출장·지출·구매 신청은 본인 것만 만들고 상태는 대기입니다. "
    "다른 임직원의 명부·근태·휴가·신청은 바꿀 수 없습니다. "
    "MCP의 일반 저장(record_create, record_update)은 관리자여도 멤버 규칙입니다. "
    "승인·반려는 관리자·소유자만 approval_decide로 하며, 부르기 전에 대상과 결과를 사용자에게 확인합니다. "
    "퇴사·복직, 멤버 역할, 연차 부여·기준 변경, 삭제, 결제, 로그인은 이 연결로 할 수 없습니다. 앱에서 하도록 안내합니다.\n"
    "출근 등록은 attendance_clock_in, 퇴근 등록은 attendance_clock_out, 야근은 overtime_request, 휴가는 leave_request, "
    "출장은 trip_request, 출장 취소·취소 요청은 trip_cancel, 출장 복귀는 trip_return, 지출은 expense_request, 구매는 purchase_request를 씁니다. "
    "출퇴근·출장 복귀 시각은 서버가 정합니다.\n"
    "메일: mail_send, estimate_send, repair_send는 실제로 외부에 메일을 보냅니다. 보내는 주소, 받는 사람, 제목, 본문을 보여 주고 확인을 받은 뒤 한 번만 부릅니다. "
    "회사 대표 메일로 보내 달라고 할 때만 send_as를 representative로 넣습니다. 보낼 수 있는 대표 메일은 mail_accounts의 representatives에 있습니다. "
    "보낸 사람·제목·기간으로 찾기는 mail_search, 받은 첨부 파일 받기는 mail_get의 part_id로 mail_attachment_download입니다. "
    "PC 파일을 붙이려면 문서함에 올리지 않고 mail_upload_link로 올린 뒤 mail_send의 attachments에 source upload로 붙입니다.\n"
    "견적: 미리보기는 estimate_draft의 docx_base64와 draft, PDF는 estimate_pdf의 pdf_base64입니다. 합계는 서버가 계산한 값을 씁니다.\n"
    "수리내역서: repair_draft로 미리보기와 재고 차감 예정(stock)을 보여 주고 확인을 받은 뒤 repair_issue를 한 번만 부릅니다. "
    "발급하면 교체 부품이 재고에서 빠지므로 재고 quantity를 따로 고치지 않습니다. 발급 취소는 앱에서 합니다.\n"
    "회사 문서는 document_search로 찾고 document_get의 extracted_text로 읽습니다. 미디어 종류는 media_kind로 고릅니다.\n"
    "미디어: 앱 사이드바의 미디어는 이 문서함입니다. ChatGPT 대화에 첨부했거나 ChatGPT가 만든 파일은 document_upload_attachment, "
    "글로 된 내용은 document_save_text, Claude가 만든 파일은 document_upload_link의 direct_url로 바로 저장합니다. "
    "업로드 페이지 링크(url)는 바로 저장할 수 없을 때만 보여 줍니다. 받기는 document_search나 document_files로 찾아 document_download의 url을 링크로 보여 줍니다. "
    "공유 문서함은 전 직원이 보므로 저장할 곳을 확인합니다.\n"
    "쓰기 도구가 실패하면 자동으로 다시 부르지 않고 오류 문구를 사용자에게 전합니다."
)


def _handler(spec: ToolSpec, transport: AsgiApiTransport):
    if spec.file_param:
        return _file_handler(spec, transport)

    async def handler(
        path_params: dict[str, Any] | None = None,
        query: dict[str, Any] | None = None,
        body: dict[str, Any] | None = None,
    ) -> str:
        return await execute_tool(spec, transport, path_params, query, body)

    handler.__name__ = spec.name
    return handler


def _file_handler(spec: ToolSpec, transport: AsgiApiTransport):
    """최상위 files를 API가 받는 body 안으로 옮깁니다."""

    async def handler(
        files: list[dict[str, Any]],
        path_params: dict[str, Any] | None = None,
        body: dict[str, Any] | None = None,
    ) -> str:
        payload = {**(body or {}), spec.file_param: files}
        return await execute_tool(spec, transport, path_params, None, payload)

    handler.__name__ = spec.name
    return handler


def _annotations(spec: ToolSpec) -> ToolAnnotations:
    safety = tool_safety(spec.method, spec.path)
    return ToolAnnotations(
        read_only_hint=safety["read_only"],
        open_world_hint=safety["open_world"],
        destructive_hint=safety["destructive"],
        idempotent_hint=safety["read_only"],
    )


def _meta(spec: ToolSpec) -> dict[str, Any]:
    meta: dict[str, Any] = {
        "justifications": tool_safety(spec.method, spec.path)["justifications"]
    }
    if spec.file_param:
        meta["openai/fileParams"] = [spec.file_param]
    return meta


def build_mcp_http(django_app: Any) -> tuple[Any, Any]:
    """Stateless Streamable HTTP 앱과 세션 매니저를 만듭니다."""
    transport = AsgiApiTransport(django_app)
    server = MCPServer(
        name="koc_erp",
        instructions=SERVER_INSTRUCTIONS,
    )
    for spec in build_catalog():
        tool = server._tool_manager.add_tool(
            _handler(spec, transport),
            name=spec.name,
            title=spec.summary[:120],
            description=spec.description,
            annotations=_annotations(spec),
            meta=_meta(spec),
            structured_output=False,
        )
        tool.parameters = spec.input_schema

    app = server.streamable_http_app(
        streamable_http_path="/mcp",
        json_response=True,
        stateless_http=True,
        transport_security=TransportSecuritySettings(
            enable_dns_rebinding_protection=False
        ),
        host="0.0.0.0",
    )
    return JwtAsgiMiddleware(app), server._lowlevel_server._session_manager
