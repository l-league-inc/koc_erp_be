from asgiref.sync import sync_to_async
from ninja import Router

from api.security import jwt_auth
from approval import service, trip_cancel
from approval.schema import (
    ApprovalDecisionResultSchema,
    ApprovalDecisionSchema,
    ApprovalItemSchema,
    ApprovalPendingSchema,
    ExpenseRequestSchema,
    PurchaseRequestSchema,
    TripCancelSchema,
    TripCancelStateSchema,
    TripRequestSchema,
)
from workspace.utils import activity_source

router = Router(tags=["Approval"])


@router.get(
    "/pending",
    summary="[C] 결재 대기 목록 조회",
    description=(
        "승인 대기 중인 휴가, 야근, 지출 신청, 구매 요청, 출장 신청과 출장 취소 요청(kind trip_cancel)입니다. "
        "관리자·소유자는 워크스페이스 전체를, 멤버는 본인 신청만 봅니다. 최근 신청 순으로 100건까지입니다."
    ),
    response=ApprovalPendingSchema,
    auth=jwt_auth,
)
async def pending_api(request, workspace_id: int):
    return await sync_to_async(service.pending)(request.auth, workspace_id)


@router.post(
    "/decide",
    summary="[C] 결재 승인·반려",
    description=(
        "관리자·소유자가 대기 중인 휴가, 야근, 지출 신청, 구매 요청, 출장 신청, 출장 취소 요청을 승인하거나 반려합니다. "
        "출장 취소 요청(trip_cancel)을 승인하면 출장 승인상태가 취소가 되고, 반려하면 승인 그대로 두고 취소반려사유를 남깁니다. "
        "멤버는 403, 대기 중이 아닌 건은 409입니다. 승인하면 승인자에 본인 임직원 기록이 들어가고 신청자에게 알림이 갑니다."
    ),
    response=ApprovalDecisionResultSchema,
    auth=jwt_auth,
)
async def decide_api(request, payload: ApprovalDecisionSchema):
    return await sync_to_async(service.decide)(
        request.auth,
        payload.workspace_id,
        payload.kind,
        payload.record_id,
        payload.decision,
        activity_source(request),
        payload.reason,
    )


@router.post(
    "/trip",
    summary="[C] 출장 신청",
    description=(
        "본인 출장을 신청합니다. 신청자는 로그인한 사용자의 임직원 기록이고 상태는 대기입니다. "
        "같은 날 시작하는 본인 출장이 대기·승인 상태로 있으면 409입니다. 관리자에게 알림이 갑니다."
    ),
    response={201: ApprovalItemSchema},
    auth=jwt_auth,
)
async def trip_request_api(request, payload: TripRequestSchema):
    item = await sync_to_async(service.request_trip)(
        request.auth,
        payload.workspace_id,
        destination=payload.destination,
        purpose=payload.purpose,
        start_date=payload.start_date,
        end_date=payload.end_date,
        estimated_cost=payload.estimated_cost,
        source=activity_source(request),
    )
    return 201, item


@router.post(
    "/trip/{record_id}/cancel",
    summary="[C] 출장 취소·취소 요청",
    description=(
        "대기 중인 본인 출장은 바로 취소하고(result cancelled), 승인된 본인 출장은 관리자에게 취소 요청을 보냅니다"
        "(result requested). 관리자·소유자는 승인된 출장도 바로 취소합니다. 취소하면 승인상태가 취소가 됩니다. "
        "본인 출장이 아니면 403, 이미 취소·반려·복귀 처리됐거나 취소 요청이 대기 중이면 409입니다."
    ),
    response=TripCancelStateSchema,
    auth=jwt_auth,
)
async def trip_cancel_api(request, record_id: int, payload: TripCancelSchema):
    return await sync_to_async(trip_cancel.cancel_trip)(
        request.auth, payload.workspace_id, record_id, payload.reason, activity_source(request)
    )


@router.get(
    "/trip/{record_id}/cancel",
    summary="[C] 출장 취소 상태",
    description=(
        "출장 상세에 보여 줄 취소 상태입니다. cancel_mode로 버튼(바로 취소·취소 요청)을 정하고, "
        "취소 요청 결과는 cancel_status와 cancel_reject_reason으로 봅니다. 신청자와 관리자·소유자만 볼 수 있습니다."
    ),
    response=TripCancelStateSchema,
    auth=jwt_auth,
)
async def trip_cancel_state_api(request, record_id: int, workspace_id: int):
    return await sync_to_async(trip_cancel.cancel_state)(request.auth, workspace_id, record_id)


@router.post(
    "/expense",
    summary="[C] 지출 신청",
    description="본인 지출 신청을 올립니다. 신청자는 로그인한 사용자의 임직원 기록이고 상태는 대기입니다.",
    response={201: ApprovalItemSchema},
    auth=jwt_auth,
)
async def expense_request_api(request, payload: ExpenseRequestSchema):
    item = await sync_to_async(service.request_expense)(
        request.auth,
        payload.workspace_id,
        title=payload.title,
        amount=payload.amount,
        spent_on=payload.spent_on,
        category=payload.category,
        reason=payload.reason,
        source=activity_source(request),
    )
    return 201, item


@router.post(
    "/purchase",
    summary="[C] 구매 요청",
    description=(
        "본인 구매 요청을 올립니다. 요청자는 로그인한 사용자의 임직원 기록이고 상태는 대기입니다. "
        "item_id와 vendor_id는 같은 워크스페이스의 재고·거래처 레코드 id입니다."
    ),
    response={201: ApprovalItemSchema},
    auth=jwt_auth,
)
async def purchase_request_api(request, payload: PurchaseRequestSchema):
    item = await sync_to_async(service.request_purchase)(
        request.auth,
        payload.workspace_id,
        title=payload.title,
        quantity=payload.quantity,
        amount=payload.amount,
        needed_on=payload.needed_on,
        reason=payload.reason,
        item_id=payload.item_id,
        vendor_id=payload.vendor_id,
        source=activity_source(request),
    )
    return 201, item
