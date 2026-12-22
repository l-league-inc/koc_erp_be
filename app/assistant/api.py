from asgiref.sync import sync_to_async
from ninja import Query, Router

from api.security import jwt_auth
from assistant import llm
from assistant.agent import (
    confirm_actions,
    create_session,
    delete_session,
    get_session_detail,
    list_sessions,
    send_message,
)
from assistant.schemas import (
    ConfirmResultSchema,
    ConfirmSchema,
    MessageCreateSchema,
    MessageResultSchema,
    ModelListSchema,
    ModelSelectSchema,
    SessionCreateSchema,
    SessionDetailSchema,
    SessionListItemSchema,
    SessionResponseSchema,
    SkillCreateSchema,
    SkillResponseSchema,
    SkillUpdateSchema,
    WorkbotChatCreateSchema,
    WorkbotChatListSchema,
    WorkbotChatSendResponseSchema,
    WorkbotDraftResponseSchema,
    WorkbotDraftSchema,
    WorkbotFollowUpRunSchema,
    WorkbotResponseSchema,
    WorkbotRunResponseSchema,
    WorkbotStatsResponseSchema,
    WorkbotUpdateSchema,
    WorkbotWriteSchema,
    WebSearchRequestSchema,
    WebSearchResponseSchema,
)
from assistant.skillbook import create_skill, delete_skill, list_skills, update_skill
from assistant.web_search import search_web
from workspace.utils import activity_source
from assistant.workbot import (
    confirm_run,
    create_workbot,
    delete_workbot,
    draft_workbot,
    get_run_detail,
    list_runs,
    list_workbots,
    run_follow_up,
    run_workbot_by_id,
    update_workbot,
    workbot_stats,
)
from assistant.workbot_chat import list_messages, send_message as send_chat_message

agent_router = Router(tags=["Agent"])
workbot_router = Router(tags=["Workbot"])
search_router = Router(tags=["Search"])


@search_router.post(
    "/",
    summary="[C] 외부 검색 조회",
    description=(
        "회사 밖에 있는 최신 정보를 검색합니다. "
        "정부지원사업, 공고, 뉴스, 법령처럼 워크스페이스에 없는 사실을 확인할 때 씁니다. "
        "결과는 title, url, content, score이고 워크스페이스에 저장하지 않습니다. "
        "검색어는 400자 이하입니다."
    ),
    response=WebSearchResponseSchema,
    auth=jwt_auth,
)
async def web_search_api(request, payload: WebSearchRequestSchema):
    return await sync_to_async(search_web)(
        payload.query,
        max_results=payload.max_results,
        time_range=payload.time_range or None,
        include_domains=payload.include_domains or None,
        topic=payload.topic or None,
    )


@agent_router.get(
    "/model",
    summary="[C] 언어 모델 목록 조회",
    description="업무 대화와 워크봇 초안에서 고를 수 있는 모델과 현재 선택을 조회합니다.",
    response=ModelListSchema,
    auth=jwt_auth,
)
async def list_model_api(request):
    return await sync_to_async(llm.list_models)(request.auth)


@agent_router.put(
    "/model",
    summary="[C] 언어 모델 선택",
    description="업무 대화와 워크봇 초안에 쓸 모델을 저장합니다.",
    response=ModelListSchema,
    auth=jwt_auth,
)
async def select_model_api(request, payload: ModelSelectSchema):
    return await sync_to_async(llm.save_model)(request.auth, payload.model)


def _dump(payload, *, exclude_unset: bool = False) -> dict:
    return payload.model_dump(exclude_unset=exclude_unset)


@agent_router.post(
    "/session",
    summary="[C] 업무 대화 시작",
    description="워크스페이스 업무 대화를 시작합니다. database_slug가 없으면 전체 영역입니다.",
    response={201: SessionResponseSchema},
    auth=jwt_auth,
)
async def create_session_api(request, payload: SessionCreateSchema):
    session = await sync_to_async(create_session)(
        request.auth,
        payload.workspace_id,
        payload.database_slug,
    )
    return 201, session


@agent_router.get(
    "/session",
    summary="[C] 업무 대화 목록 조회",
    description="호출자의 최근 대화 50개를 조회합니다. workspace_id가 있으면 그 공간만 돌려줍니다.",
    response=list[SessionListItemSchema],
    auth=jwt_auth,
)
async def list_session_api(request, workspace_id: int | None = Query(None)):
    return await sync_to_async(list_sessions)(request.auth, workspace_id)


@agent_router.get(
    "/session/{session_id}",
    summary="[C] 업무 대화 조회",
    description="대화의 메시지와 초안을 시간순으로 조회합니다.",
    response=SessionDetailSchema,
    auth=jwt_auth,
)
async def get_session_api(request, session_id: int):
    return await sync_to_async(get_session_detail)(request.auth, session_id)


@agent_router.delete(
    "/session/{session_id}",
    summary="[C] 업무 대화 삭제",
    description="호출자의 대화를 소프트 삭제합니다. 목록과 상세 조회에서 빠집니다.",
    response={204: None},
    auth=jwt_auth,
)
async def delete_session_api(request, session_id: int):
    await sync_to_async(delete_session)(request.auth, session_id)
    return 204, None


@agent_router.post(
    "/session/{session_id}/message",
    summary="[C] 업무 대화 메시지",
    description="문장을 해석해 조회하고, 레코드 생성·수정은 초안으로 돌려줍니다.",
    response=MessageResultSchema,
    auth=jwt_auth,
)
async def send_message_api(request, session_id: int, payload: MessageCreateSchema):
    return await sync_to_async(send_message)(
        request.auth,
        session_id,
        payload.content,
        payload.model,
    )


@agent_router.post(
    "/session/{session_id}/confirm",
    summary="[C] 업무 초안 확정",
    description="대기 중인 초안을 확정합니다. 레코드와 스킬은 저장하고, 메일은 발송하고, 견적서는 파일을 만듭니다. 확정 사실은 대화 메시지로 남습니다.",
    response=ConfirmResultSchema,
    auth=jwt_auth,
)
async def confirm_session_api(request, session_id: int, payload: ConfirmSchema):
    return await sync_to_async(confirm_actions)(request.auth, session_id, payload.action_ids)


@agent_router.get(
    "/skill",
    summary="[C] 업무 스킬 목록 조회",
    description="고정 스킬과 워크스페이스 스킬을 조회합니다. 고정 스킬은 id가 없습니다.",
    response=list[SkillResponseSchema],
    auth=jwt_auth,
)
async def list_skill_api(request, workspace_id: int = Query(...)):
    return await sync_to_async(list_skills)(request.auth, workspace_id)


@agent_router.post(
    "/skill",
    summary="[C] 업무 스킬 생성",
    description="워크스페이스 스킬을 만듭니다. 고정 스킬 이름은 쓸 수 없습니다.",
    response={201: SkillResponseSchema},
    auth=jwt_auth,
)
async def create_skill_api(request, payload: SkillCreateSchema):
    skill = await sync_to_async(create_skill)(request.auth, _dump(payload))
    return 201, skill


@agent_router.patch(
    "/skill/{skill_id}",
    summary="[C] 업무 스킬 수정",
    description="설명, 본문, 활성 상태를 수정합니다. 고정 스킬은 수정할 수 없습니다.",
    response=SkillResponseSchema,
    auth=jwt_auth,
)
async def update_skill_api(request, skill_id: int, payload: SkillUpdateSchema):
    return await sync_to_async(update_skill)(
        request.auth,
        skill_id,
        _dump(payload, exclude_unset=True),
    )


@agent_router.delete(
    "/skill/{skill_id}",
    summary="[C] 업무 스킬 삭제",
    description="워크스페이스 스킬을 소프트 삭제합니다. 고정 스킬은 삭제할 수 없습니다.",
    response={204: None},
    auth=jwt_auth,
)
async def delete_skill_api(request, skill_id: int):
    await sync_to_async(delete_skill)(request.auth, skill_id)
    return 204, None


@workbot_router.get(
    "",
    summary="[C] 워크봇 목록 조회",
    description="속한 워크스페이스의 워크봇을 조회합니다.",
    response=list[WorkbotResponseSchema],
    auth=jwt_auth,
)
async def list_workbot_api(request):
    return await sync_to_async(list_workbots)(request.auth)


@workbot_router.post(
    "",
    summary="[C] 워크봇 생성",
    description="저장된 실행 명세와 일정으로 워크봇을 만듭니다.",
    response={201: WorkbotResponseSchema},
    auth=jwt_auth,
)
async def create_workbot_api(request, payload: WorkbotWriteSchema):
    bot = await sync_to_async(create_workbot)(request.auth, _dump(payload), activity_source(request))
    return 201, bot


@workbot_router.get(
    "/stats",
    summary="[C] 워크봇 통계 조회",
    description="활성 수, 이번 달 실행 수, 성공률, 절약 시간을 조회합니다.",
    response=WorkbotStatsResponseSchema,
    auth=jwt_auth,
)
async def workbot_stats_api(request):
    return await sync_to_async(workbot_stats)(request.auth)


@workbot_router.get(
    "/run",
    summary="[C] 워크봇 실행 이력 조회",
    description="최근 실행 50건을 조회합니다.",
    response=list[WorkbotRunResponseSchema],
    auth=jwt_auth,
)
async def list_run_api(request, workbot_id: int | None = Query(None)):
    return await sync_to_async(list_runs)(request.auth, workbot_id)


@workbot_router.get(
    "/run/{run_id}",
    summary="[C] 워크봇 실행 상세 조회",
    description=(
        "실행 하나의 상태, 진행 단계(step_total, step_index, step_name), 구조화한 결과(result)를 조회합니다. "
        "status가 running이면 실행 중이고 단계가 계속 바뀝니다."
    ),
    response=WorkbotRunResponseSchema,
    auth=jwt_auth,
)
async def get_run_api(request, run_id: int):
    return await sync_to_async(get_run_detail)(request.auth, run_id)


@workbot_router.post(
    "/run/{run_id}/follow-up/{index}",
    summary="[C] 워크봇 후속 동작 실행",
    description=(
        "실행 결과 result.follow_ups의 index번째(0부터) 레코드 만들기를 실행합니다. "
        "title·values를 보내면 제안 값 대신 그 값으로 만듭니다. 한 번만 실행되고, "
        "만든 사람이나 관리자만 할 수 있습니다."
    ),
    response=WorkbotRunResponseSchema,
    auth=jwt_auth,
)
async def run_follow_up_api(request, run_id: int, index: int, payload: WorkbotFollowUpRunSchema):
    return await sync_to_async(run_follow_up)(
        request.auth,
        run_id,
        index,
        _dump(payload, exclude_unset=True),
        activity_source(request),
    )


@workbot_router.post(
    "/chat",
    summary="[C] 워크봇 대화 보내기",
    description=(
        "문장을 저장하고 맞는 처리를 정해 워크봇 답을 저장합니다. decision은 run(기존 봇 지금 실행), "
        "select(기존 봇 안내), draft(새 봇 초안), reply(답만) 중 하나입니다. run이면 실행이 running으로 "
        "먼저 돌아오므로 GET /run/{run_id}로 단계와 결과를 확인합니다."
    ),
    response={201: WorkbotChatSendResponseSchema},
    auth=jwt_auth,
)
async def send_chat_api(request, payload: WorkbotChatCreateSchema):
    result = await sync_to_async(send_chat_message)(
        request.auth,
        payload.workspace_id,
        payload.content,
        payload.model,
        activity_source(request),
    )
    return 201, result


@workbot_router.get(
    "/chat",
    summary="[C] 워크봇 대화 기록 조회",
    description=(
        "내 워크봇 대화를 최근 순으로 조회합니다. next_before_id를 before_id로 넘기면 그 이전 메시지를 "
        "이어 받습니다. limit는 1~100이고 기본 30입니다."
    ),
    response=WorkbotChatListSchema,
    auth=jwt_auth,
)
async def list_chat_api(
    request,
    workspace_id: int | None = Query(None),
    before_id: int | None = Query(None),
    limit: int = Query(30),
):
    return await sync_to_async(list_messages)(request.auth, workspace_id, before_id, limit)


@workbot_router.post(
    "/draft",
    summary="[C] 워크봇 초안 작성",
    description="자연어 지시를 워크봇 초안으로 바꿉니다. 저장하지 않습니다.",
    response=WorkbotDraftResponseSchema,
    auth=jwt_auth,
)
async def draft_workbot_api(request, payload: WorkbotDraftSchema):
    return await sync_to_async(draft_workbot)(
        request.auth,
        payload.workspace_id,
        payload.instruction,
        payload.model,
    )


@workbot_router.post(
    "/{workbot_id}/run",
    summary="[C] 워크봇 실행",
    description="저장된 명세로 워크봇을 지금 실행합니다.",
    response=WorkbotRunResponseSchema,
    auth=jwt_auth,
)
async def run_workbot_api(request, workbot_id: int):
    return await sync_to_async(run_workbot_by_id)(
        request.auth, workbot_id, activity_source(request)
    )


@workbot_router.post(
    "/run/{run_id}/confirm",
    summary="[C] 워크봇 실행 확정",
    description="확인 대기 중인 실행을 반영합니다.",
    response=WorkbotRunResponseSchema,
    auth=jwt_auth,
)
async def confirm_run_api(request, run_id: int):
    return await sync_to_async(confirm_run)(request.auth, run_id, activity_source(request))


@workbot_router.patch(
    "/{workbot_id}",
    summary="[C] 워크봇 수정",
    description="이름, 일정, 명세, 활성 상태를 수정합니다.",
    response=WorkbotResponseSchema,
    auth=jwt_auth,
)
async def update_workbot_api(request, workbot_id: int, payload: WorkbotUpdateSchema):
    return await sync_to_async(update_workbot)(
        request.auth,
        workbot_id,
        _dump(payload, exclude_unset=True),
        activity_source(request),
    )


@workbot_router.delete(
    "/{workbot_id}",
    summary="[C] 워크봇 삭제",
    description="워크봇을 소프트 삭제합니다.",
    response={204: None},
    auth=jwt_auth,
)
async def delete_workbot_api(request, workbot_id: int):
    await sync_to_async(delete_workbot)(request.auth, workbot_id)
    return 204, None
