from asgiref.sync import sync_to_async
from ninja import Query, Router

from api.security import jwt_auth
from dashboard import service
from dashboard.schema import (
    DashboardActivitySchema,
    DashboardLeaveSchema,
    DashboardMailSchema,
    DashboardSummarySchema,
)

router = Router(tags=["Dashboard"])


@router.get(
    "/summary",
    summary="[C] 대시보드 요약",
    description=(
        "오늘 출근·근무 중·휴가 인원과 확인이 필요한 항목(양식 제출, 워크봇 실행 확정, "
        "미처리 A/S, 구매 요청 승인) 건수입니다. 인원은 모두에게 같고, 멤버는 본인 워크봇과 "
        "미처리 A/S만 셉니다. 양식·구매 요청 승인은 관리자·소유자에게만 셉니다."
    ),
    response=DashboardSummarySchema,
    auth=jwt_auth,
)
async def summary_api(request, workspace_id: int):
    return await sync_to_async(service.summary)(request.auth, workspace_id)


@router.get(
    "/activity",
    summary="[C] 최근 활동(전체 멤버)",
    description="워크스페이스 레코드의 생성·수정 활동을 최신순으로 돌려줍니다. limit은 1~50, 기본 20입니다.",
    response=list[DashboardActivitySchema],
    auth=jwt_auth,
)
async def activity_api(request, workspace_id: int, limit: int = Query(service.ACTIVITY_DEFAULT, ge=1, le=service.ACTIVITY_MAX)):
    return await sync_to_async(service.activity)(request.auth, workspace_id, limit)


@router.get(
    "/leave",
    summary="[C] 임직원 연차 현황",
    description=(
        "관리자·소유자는 전체 임직원 연차, 합계, 잔여 3일 미만 임직원을 받습니다. "
        "멤버는 본인 연차(mine)만 받습니다."
    ),
    response=DashboardLeaveSchema,
    auth=jwt_auth,
)
async def leave_api(request, workspace_id: int):
    return await sync_to_async(service.leave)(request.auth, workspace_id)


@router.get(
    "/mail",
    summary="[C] 이메일 요약·긴급 메일(전체 멤버)",
    description=(
        "관리자·소유자만 볼 수 있습니다. 멤버별 오늘 메일·긴급 메일 수와 언어 모델 요약, "
        "최근 7일 긴급 메일 목록입니다. 요약은 30분 동안 저장해 두며 refresh=true면 다시 만듭니다. "
        "언어 모델 호출이 실패하면 이전 요약을 summary_stale=true로 돌려줍니다."
    ),
    response=DashboardMailSchema,
    auth=jwt_auth,
)
async def mail_api(request, workspace_id: int, refresh: bool = False):
    return await sync_to_async(service.mail)(request.auth, workspace_id, refresh=refresh)
