from asgiref.sync import sync_to_async
from ninja import Router

from api.security import jwt_auth
from employee import service
from employee.schema import EmploymentSchema, ReinstateSchema, ResignSchema

router = Router(tags=["Employee"])


@router.get(
    "/{record_id}/employment",
    summary="[C] 재직상태 조회",
    description="임직원 레코드의 재직상태, 퇴사일, 연결된 계정의 로그인 가능 여부입니다.",
    response=EmploymentSchema,
    auth=jwt_auth,
)
async def employment_api(request, workspace_id: int, record_id: int):
    return await sync_to_async(service.employment)(request.auth, workspace_id, record_id)


@router.post(
    "/resign",
    summary="[C] 퇴사 처리",
    description=(
        "재직상태를 퇴사로, 퇴사일을 받은 날짜(없으면 오늘)로 저장합니다. "
        "사내 이메일과 같은 계정은 로그인이 막히고 발급된 토큰이 모두 지워집니다. "
        "워크스페이스 owner/admin만 부를 수 있습니다."
    ),
    response=EmploymentSchema,
    auth=jwt_auth,
)
async def resign_api(request, payload: ResignSchema):
    return await sync_to_async(service.resign)(
        request.auth, payload.workspace_id, payload.record_id, payload.left_on
    )


@router.post(
    "/reinstate",
    summary="[C] 복직 처리",
    description=(
        "퇴사 상태인 임직원을 재직 또는 휴직으로 되돌리고 퇴사일을 비웁니다. "
        "연결된 계정은 다시 로그인할 수 있습니다. 워크스페이스 owner/admin만 부를 수 있습니다."
    ),
    response=EmploymentSchema,
    auth=jwt_auth,
)
async def reinstate_api(request, payload: ReinstateSchema):
    return await sync_to_async(service.reinstate)(
        request.auth, payload.workspace_id, payload.record_id, payload.status
    )
