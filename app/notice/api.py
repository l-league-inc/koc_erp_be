from typing import List

from asgiref.sync import sync_to_async
from ninja import Query, Router
from ninja.pagination import paginate

from api.security import jwt_auth, notice_manager_auth
from notice import utils
from notice.inbound import (
    NoticeAdminFilterSchema,
    NoticeCreateSchema,
    NoticeFilterSchema,
    NoticeUpdateSchema,
)
from notice.outbound import (
    NoticeReadResponseSchema,
    NoticeResponseSchema,
    NoticeUnreadCountSchema,
)

router = Router(tags=["Notice"])


@router.get(
    "/admin",
    summary="[A] 관리자 공지사항 목록",
    description=(
        "비공개를 포함한 공지사항 목록입니다. 고정 공지가 먼저, 그다음 최신순입니다. "
        "임시 저장 수는 hidden=true로 조회한 totalCnt입니다."
    ),
    response=List[NoticeResponseSchema],
    auth=notice_manager_auth,
)
@paginate
async def get_admin_notices(request, filters: NoticeAdminFilterSchema = Query(...)):
    notices = await sync_to_async(utils.list_admin_notices)(request.auth)
    return filters.filter(notices)


@router.post(
    "/admin",
    summary="[A] 관리자 공지사항 생성",
    description=(
        "공지사항을 생성합니다. hidden=true면 임시 저장이고, 공개로 만들면 "
        "send_notification이 true일 때 전 직원에게 알림을 보냅니다."
    ),
    response={201: NoticeResponseSchema},
    auth=notice_manager_auth,
)
async def create_notice(request, payload: NoticeCreateSchema):
    return 201, await sync_to_async(utils.create_notice)(request.auth, payload.dict())


@router.get(
    "/admin/{notice_id}",
    summary="[A] 관리자 공지사항 상세 조회",
    description="공지사항 상세를 조회합니다.",
    response={200: NoticeResponseSchema},
    auth=notice_manager_auth,
)
async def get_admin_notice(request, notice_id: int):
    return await sync_to_async(utils.get_admin_notice)(request.auth, notice_id)


@router.patch(
    "/admin/{notice_id}",
    summary="[A] 관리자 공지사항 수정",
    description=(
        "공지사항을 수정합니다. 비공개에서 공개로 바꾸면 send_notification이 true일 때 "
        "전 직원에게 알림을 보냅니다. 알림은 공지마다 한 번만 갑니다."
    ),
    response={200: NoticeResponseSchema},
    auth=notice_manager_auth,
)
async def update_notice(request, notice_id: int, payload: NoticeUpdateSchema):
    data = payload.dict(exclude_unset=True)
    return await sync_to_async(utils.update_notice)(request.auth, notice_id, data)


@router.delete(
    "/admin/{notice_id}",
    summary="[A] 관리자 공지사항 삭제",
    description="공지사항을 삭제합니다.",
    response={204: None},
    auth=notice_manager_auth,
)
async def delete_notice(request, notice_id: int):
    await sync_to_async(utils.delete_notice)(request.auth, notice_id)
    return 204, None


@router.get(
    "",
    summary="[C] 공지사항 목록",
    description=(
        "공개된 공지사항 목록입니다. 고정 공지가 먼저, 그다음 최신순입니다. "
        "비공개 공지는 나오지 않습니다."
    ),
    response=List[NoticeResponseSchema],
    auth=jwt_auth,
)
@paginate
async def get_notices(request, filters: NoticeFilterSchema = Query(...)):
    notices = await sync_to_async(utils.list_notices)(request.auth)
    return filters.filter(notices)


@router.get(
    "/unread-count",
    summary="[C] 안 읽은 공지사항 수",
    description="로그인한 사용자가 아직 읽지 않은 공개 공지 수입니다.",
    response=NoticeUnreadCountSchema,
    auth=jwt_auth,
)
async def get_unread_notice_count(request):
    return {"unread_count": await sync_to_async(utils.count_unread)(request.auth)}


@router.get(
    "/{notice_id}",
    summary="[C] 공지사항 상세 조회",
    description="공지사항 상세를 조회합니다. 읽음 처리는 따로 호출합니다.",
    response={200: NoticeResponseSchema},
    auth=jwt_auth,
)
async def get_notice(request, notice_id: int):
    return await sync_to_async(utils.view_notice)(request.auth, notice_id)


@router.post(
    "/{notice_id}/read",
    summary="[C] 공지사항 읽음 처리",
    description="공지사항을 읽음 처리합니다. 여러 번 불러도 결과가 같습니다.",
    response=NoticeReadResponseSchema,
    auth=jwt_auth,
)
async def read_notice(request, notice_id: int):
    return await sync_to_async(utils.mark_read)(request.auth, notice_id)
