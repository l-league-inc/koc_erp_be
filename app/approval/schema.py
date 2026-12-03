import datetime as dt
from typing import Any, Literal, Optional

from ninja import Field, Schema

ApprovalKind = Literal["leave", "overtime", "expense", "purchase", "trip"]


class ApprovalEmployeeSchema(Schema):
    id: int = Field(description="임직원 레코드 id")
    title: str = Field(description="임직원 이름")


class ApprovalItemSchema(Schema):
    kind: ApprovalKind = Field(
        description="leave 휴가, overtime 야근, expense 지출 신청, purchase 구매 요청, trip 출장 신청"
    )
    kind_label: str = Field(description="종류 이름(휴가, 야근, 지출 신청, 구매 요청, 출장 신청)")
    record_id: int = Field(description="결정할 레코드 id")
    database_id: int = Field(description="레코드가 있는 데이터베이스 id")
    title: str = Field(description="레코드 제목")
    employee: Optional[ApprovalEmployeeSchema] = Field(None, description="신청한 임직원")
    requested_at: dt.datetime = Field(description="신청 시각. 야근은 신청이 들어간 근무 기록의 마지막 수정 시각입니다.")
    values: dict[str, Any] = Field(description="종류별 요약 값(기간, 일수, 금액, 사유 등)")


class ApprovalPendingSchema(Schema):
    is_manager: bool = Field(description="true면 워크스페이스 전체 대기 건, false면 본인 대기 건입니다.")
    count: int = Field(description="items 개수")
    items: list[ApprovalItemSchema] = Field(description="최근 신청 순")


class ApprovalDecisionSchema(Schema):
    workspace_id: int = Field(description="워크스페이스 id")
    kind: ApprovalKind = Field(description="leave, overtime, expense, purchase, trip")
    record_id: int = Field(description="결재 대기 목록의 record_id")
    decision: Literal["승인", "반려"] = Field(description="승인 또는 반려")
    reason: str = Field("", max_length=500, description="반려 사유. 선택이고 반려할 때만 저장합니다")


class ApprovalDecisionResultSchema(Schema):
    kind: ApprovalKind
    record_id: int
    title: str = Field(description="레코드 제목")
    status: str = Field(description="저장된 상태(승인 또는 반려)")
    reject_reason: str = Field("", description="저장된 반려 사유. 없으면 빈 문자열")


class TripRequestSchema(Schema):
    workspace_id: int = Field(description="워크스페이스 id")
    destination: str = Field("", max_length=200, description="출장지")
    purpose: str = Field("", max_length=1000, description="출장 목적")
    start_date: dt.date = Field(description="출장 시작일 YYYY-MM-DD")
    end_date: Optional[dt.date] = Field(None, description="출장 종료일. 비우면 시작일과 같습니다.")
    estimated_cost: Optional[int] = Field(None, ge=0, description="예상 경비(원)")


class ExpenseRequestSchema(Schema):
    workspace_id: int = Field(description="워크스페이스 id")
    title: str = Field("", max_length=300, description="신청명. 비우면 날짜·이름·분류로 만듭니다.")
    amount: int = Field(ge=0, description="금액(원)")
    spent_on: dt.date = Field(description="지출일 YYYY-MM-DD")
    category: str = Field("", max_length=50, description="지출분류. 예: 식대, 교통비, 소모품, 기타")
    reason: str = Field("", max_length=1000, description="사유")


class PurchaseRequestSchema(Schema):
    workspace_id: int = Field(description="워크스페이스 id")
    title: str = Field(min_length=1, max_length=300, description="요청명")
    item_id: Optional[int] = Field(None, description="품목(재고 데이터베이스 inventory) 레코드 id")
    quantity: Optional[int] = Field(None, ge=0, description="수량")
    amount: Optional[int] = Field(None, ge=0, description="예상금액(원)")
    vendor_id: Optional[int] = Field(None, description="거래처(clients) 레코드 id")
    needed_on: Optional[dt.date] = Field(None, description="필요일 YYYY-MM-DD")
    reason: str = Field("", max_length=1000, description="사유")
