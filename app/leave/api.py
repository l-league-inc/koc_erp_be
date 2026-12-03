from datetime import date
from typing import Optional

from asgiref.sync import sync_to_async
from ninja import Router

from api.security import jwt_auth
from leave import service
from workspace.utils import activity_source
from leave.schema import (
    LeaveBalanceSchema,
    LeaveDecisionSchema,
    LeaveGrantCreateSchema,
    LeaveGrantSchema,
    LeavePolicySchema,
    LeavePolicyUpdateSchema,
    LeavePreviewSchema,
    LeaveRequestSchema,
    LeaveResultSchema,
)

router = Router(tags=["Leave"])


@router.get(
    "/balance",
    summary="[C] 연차 잔여 조회",
    description=(
        "총연차, 사용, 대기, 잔여를 돌려줍니다. employee_id를 비우면 본인입니다. "
        "다른 임직원은 관리자·소유자만 볼 수 있습니다. as_of를 주면 그날이 속한 연차 기간으로 계산합니다."
    ),
    response=LeaveBalanceSchema,
    auth=jwt_auth,
)
async def balance_api(
    request,
    workspace_id: int,
    employee_id: Optional[int] = None,
    as_of: Optional[date] = None,
):
    return await sync_to_async(service.my_balance)(request.auth, workspace_id, employee_id, as_of)


@router.get(
    "/balances",
    summary="[C] 전체 임직원 연차 잔여",
    description="퇴사자를 뺀 모든 임직원의 연차 잔여입니다. 관리자·소유자만 볼 수 있습니다.",
    response=list[LeaveBalanceSchema],
    auth=jwt_auth,
)
async def balances_api(request, workspace_id: int, as_of: Optional[date] = None):
    return await sync_to_async(service.all_balances)(request.auth, workspace_id, as_of)


@router.get(
    "/preview",
    summary="[C] 휴가 사용일수 미리보기",
    description=(
        "본인 휴가를 신청하기 전에 사용일수와 신청 뒤 남는 일수를 계산합니다. 저장하지 않습니다. "
        "기간·유형 오류는 신청과 같은 400이고, 잔여가 모자라면 can_request=false와 message로 알려 줍니다."
    ),
    response=LeavePreviewSchema,
    auth=jwt_auth,
)
async def preview_api(
    request,
    workspace_id: int,
    leave_type: str,
    start_date: date,
    end_date: Optional[date] = None,
):
    return await sync_to_async(service.preview_leave)(
        request.auth, workspace_id, leave_type, start_date, end_date
    )


@router.post(
    "/request",
    summary="[C] 휴가 신청",
    description=(
        "본인 휴가를 대기 상태로 신청합니다. 연차는 평일 수, 오전반차·오후반차는 0.5일로 서버가 계산합니다. "
        "연차·반차가 신청 가능 일수(잔여 − 대기)를 넘으면 409입니다."
    ),
    response=LeaveResultSchema,
    auth=jwt_auth,
)
async def request_api(request, payload: LeaveRequestSchema):
    return await sync_to_async(service.request_leave)(
        request.auth,
        payload.workspace_id,
        payload.leave_type,
        payload.start_date,
        payload.end_date,
        payload.reason,
        activity_source(request),
    )


@router.post(
    "/decide",
    summary="[C] 휴가 승인·반려",
    description="관리자·소유자가 대기 중인 휴가를 승인하거나 반려합니다. 승인하면 잔여 연차에서 빠집니다.",
    response=LeaveResultSchema,
    auth=jwt_auth,
)
async def decide_api(request, payload: LeaveDecisionSchema):
    return await sync_to_async(service.decide_leave)(
        request.auth,
        payload.workspace_id,
        payload.record_id,
        payload.decision,
        activity_source(request),
        payload.reason,
    )


@router.get(
    "/policy",
    summary="[C] 연차 부여 기준 조회",
    description="hire_date(입사일 기준) 또는 fiscal_year(회계연도 기준)입니다. 바꾼 적이 없으면 hire_date입니다.",
    response=LeavePolicySchema,
    auth=jwt_auth,
)
async def policy_api(request, workspace_id: int):
    return await sync_to_async(service.get_policy)(request.auth, workspace_id)


@router.put(
    "/policy",
    summary="[C] 연차 부여 기준 변경",
    description="관리자·소유자가 워크스페이스의 연차 부여 기준을 바꿉니다. 잔여는 바로 새 기준으로 다시 계산됩니다.",
    response=LeavePolicySchema,
    auth=jwt_auth,
)
async def set_policy_api(request, payload: LeavePolicyUpdateSchema):
    return await sync_to_async(service.set_policy)(request.auth, payload.workspace_id, payload.basis)


@router.post(
    "/grant",
    summary="[C] 휴가 추가 부여",
    description="관리자·소유자가 임직원에게 법정 연차와 별도로 휴가를 더 줍니다. 부여일이 속한 연차 기간의 총연차에 더해집니다.",
    response={201: LeaveGrantSchema},
    auth=jwt_auth,
)
async def grant_api(request, payload: LeaveGrantCreateSchema):
    grant = await sync_to_async(service.grant_leave)(
        request.auth,
        payload.workspace_id,
        payload.employee_id,
        payload.days,
        payload.reason,
        payload.granted_on,
    )
    return 201, grant


@router.get(
    "/grants",
    summary="[C] 휴가 부여 내역",
    description="employee_id를 비우면 멤버는 본인 내역, 관리자·소유자는 전체 내역입니다.",
    response=list[LeaveGrantSchema],
    auth=jwt_auth,
)
async def grants_api(request, workspace_id: int, employee_id: Optional[int] = None):
    return await sync_to_async(service.list_grants)(request.auth, workspace_id, employee_id)


@router.delete(
    "/grant/{grant_id}",
    summary="[C] 휴가 부여 취소",
    description="관리자·소유자가 추가 부여를 취소합니다. 총연차에서 그만큼 빠집니다.",
    response={204: None},
    auth=jwt_auth,
)
async def cancel_grant_api(request, grant_id: int, workspace_id: int):
    await sync_to_async(service.cancel_grant)(request.auth, workspace_id, grant_id)
    return 204, None
