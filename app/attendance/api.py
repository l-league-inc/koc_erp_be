from asgiref.sync import sync_to_async
from ninja import Router

from api.security import jwt_auth
from attendance import service
from workspace.utils import activity_source
from attendance.schema import (
    AttendanceActionSchema,
    AttendanceStatusSchema,
    OvertimeDecisionSchema,
    OvertimeRequestSchema,
)

router = Router(tags=["Attendance"])


@router.get(
    "/today",
    summary="[C] 오늘 출퇴근 조회",
    description="로그인한 사용자의 오늘 출근·퇴근 상태입니다. 출근 전 none, 출근만 됨 in, 퇴근까지 됨 out입니다.",
    response=AttendanceStatusSchema,
    auth=jwt_auth,
)
async def today_api(request, workspace_id: int):
    return await sync_to_async(service.today_status)(request.auth, workspace_id)


@router.post(
    "/clock-in",
    summary="[C] 출근",
    description="지금 시각을 출근시각에 넣습니다. 시각은 받지 않습니다. 오늘 행이 있고 출근시각만 비어 있으면 그 칸을 채웁니다.",
    response=AttendanceStatusSchema,
    auth=jwt_auth,
)
async def clock_in_api(request, payload: AttendanceActionSchema):
    return await sync_to_async(service.clock_in)(
        request.auth, payload.workspace_id, activity_source(request)
    )


@router.post(
    "/clock-out",
    summary="[C] 퇴근",
    description="오늘 출근 행의 퇴근시각에 지금 시각을 넣습니다. 시각은 받지 않습니다.",
    response=AttendanceStatusSchema,
    auth=jwt_auth,
)
async def clock_out_api(request, payload: AttendanceActionSchema):
    return await sync_to_async(service.clock_out)(
        request.auth, payload.workspace_id, activity_source(request)
    )


@router.post(
    "/trip-return",
    summary="[C] 출장 복귀",
    description=(
        "오늘 진행 중인 본인 출장의 복귀시각에 지금 시각을 넣습니다. 시각은 받지 않습니다. "
        "퇴근시각은 건드리지 않아 근무 중 상태가 유지됩니다. 출근한 뒤 퇴근 전에만 됩니다."
    ),
    response=AttendanceStatusSchema,
    auth=jwt_auth,
)
async def trip_return_api(request, payload: AttendanceActionSchema):
    return await sync_to_async(service.return_from_trip)(
        request.auth, payload.workspace_id, activity_source(request)
    )


@router.post(
    "/overtime",
    summary="[C] 야근 신청",
    description="오늘 출근 행에 야근 시간(분)을 신청합니다. 상태는 대기이며 관리자 승인 전에는 반영되지 않습니다.",
    response=AttendanceStatusSchema,
    auth=jwt_auth,
)
async def request_overtime_api(request, payload: OvertimeRequestSchema):
    return await sync_to_async(service.request_overtime)(
        request.auth,
        payload.workspace_id,
        payload.minutes,
        payload.reason,
        activity_source(request),
    )


@router.post(
    "/overtime/decide",
    summary="[C] 야근 승인",
    description="관리자 또는 소유자가 야근 신청을 승인하거나 반려합니다.",
    response=AttendanceStatusSchema,
    auth=jwt_auth,
)
async def decide_overtime_api(request, payload: OvertimeDecisionSchema):
    return await sync_to_async(service.decide_overtime)(
        request.auth,
        payload.workspace_id,
        payload.record_id,
        payload.decision,
        activity_source(request),
        payload.reason,
    )
