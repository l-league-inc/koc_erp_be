from datetime import date, datetime
from decimal import Decimal
from typing import Literal, Optional

from ninja import Field, ModelSchema, Schema

from leave.models import LeaveGrant, LeavePolicy


class LeaveBalanceSchema(Schema):
    employee_id: int = Field(description="임직원 레코드 id")
    employee_title: str = Field(description="임직원 이름")
    basis: Literal["hire_date", "fiscal_year"] = Field(description="hire_date 입사일 기준, fiscal_year 회계연도 기준")
    as_of: date = Field(description="계산 기준일")
    period_start: date = Field(description="연차 기간 시작일")
    period_end: date = Field(description="연차 기간 종료일(포함)")
    hired_on: Optional[date] = Field(None, description="입사일")
    hired_on_missing: bool = Field(description="입사일이 비어 법정 연차를 0으로 계산했으면 true")
    statutory_days: float = Field(description="법정 연차")
    granted_days: float = Field(description="대표가 추가로 준 휴가")
    total_days: float = Field(description="총연차 = 법정 + 추가")
    used_days: float = Field(description="승인된 연차·반차")
    pending_days: float = Field(description="승인 대기 연차·반차")
    remaining_days: float = Field(description="잔여 = 총연차 − 사용")
    available_days: float = Field(description="지금 더 신청할 수 있는 일수 = 잔여 − 대기")


class LeaveRequestSchema(Schema):
    workspace_id: int = Field(description="워크스페이스 id")
    leave_type: str = Field(
        description="휴가유형. 연차·오전반차·오후반차(예전 반차 포함)는 잔여에서 빠지고, 그 밖의 유형은 기록만 합니다."
    )
    start_date: date = Field(description="시작일")
    end_date: Optional[date] = Field(None, description="종료일. 비우면 시작일과 같습니다.")
    reason: str = Field("", max_length=500, description="휴가사유")


class LeavePreviewSchema(Schema):
    leave_type: str = Field(description="휴가유형(선택지 이름으로 맞춘 값)")
    start_date: date = Field(description="시작일")
    end_date: date = Field(description="종료일. 요청에서 비웠으면 시작일과 같습니다.")
    days: float = Field(description="이 신청에 쓰일 사용일수. 연차는 평일 수, 반차는 0.5")
    deductible: bool = Field(description="잔여 연차에서 빠지는 유형이면 true")
    balance: Optional[LeaveBalanceSchema] = Field(
        None, description="신청 전 잔여 연차. 차감 유형이 아니면 null"
    )
    available_after: Optional[float] = Field(
        None, description="신청하면 남는 신청 가능 일수 = 신청 가능 − 사용일수. 차감 유형이 아니면 null"
    )
    can_request: bool = Field(description="지금 신청할 수 있으면 true")
    message: str = Field("", description="신청할 수 없을 때 그 이유. 신청 API의 409 문구와 같습니다")


class LeaveDecisionSchema(Schema):
    workspace_id: int = Field(description="워크스페이스 id")
    record_id: int = Field(description="휴가 레코드 id")
    decision: Literal["승인", "반려"] = Field(description="승인 또는 반려")
    reason: str = Field("", max_length=500, description="반려 사유. 선택이고 반려할 때만 저장합니다")


class LeaveRecordSchema(Schema):
    record_id: int = Field(description="휴가 레코드 id")
    title: str = Field(description="휴가신청명")
    employee_id: Optional[int] = Field(None, description="임직원 레코드 id")
    employee_title: str = Field("", description="임직원 이름")
    leave_type: str = Field("", description="휴가유형")
    start_date: Optional[date] = Field(None, description="시작일")
    end_date: Optional[date] = Field(None, description="종료일")
    days: Optional[float] = Field(None, description="사용일수")
    approval_status: str = Field("", description="대기, 승인, 반려")
    reason: str = Field("", description="휴가사유")
    reject_reason: str = Field("", description="반려 사유. 없으면 빈 문자열")
    approver_id: Optional[int] = Field(None, description="승인자 임직원 레코드 id")
    approver_title: str = Field("", description="승인자 이름")


class LeaveResultSchema(Schema):
    leave: LeaveRecordSchema = Field(description="저장된 휴가")
    balance: Optional[LeaveBalanceSchema] = Field(None, description="저장 후 신청자 잔여 연차")


class LeavePolicySchema(ModelSchema):
    workspace_id: int = Field(description="워크스페이스 id")
    updated_at: Optional[datetime] = Field(None, description="마지막 변경 시각. 한 번도 바꾸지 않았으면 null")

    class Meta:
        model = LeavePolicy
        fields = ("basis",)


class LeavePolicyUpdateSchema(Schema):
    workspace_id: int = Field(description="워크스페이스 id")
    basis: Literal["hire_date", "fiscal_year"] = Field(description="hire_date 입사일 기준, fiscal_year 회계연도 기준")


class LeaveGrantCreateSchema(Schema):
    workspace_id: int = Field(description="워크스페이스 id")
    employee_id: int = Field(description="임직원 레코드 id")
    days: Decimal = Field(gt=0, le=365, max_digits=4, decimal_places=1, description="더 줄 일수. 0.5일 단위")
    reason: str = Field("", max_length=200, description="부여 사유")
    granted_on: Optional[date] = Field(None, description="부여일. 이 날짜가 속한 연차 기간에 더합니다. 비우면 오늘")


class LeaveGrantSchema(ModelSchema):
    days: float = Field(description="부여 일수")
    employee_id: int = Field(description="임직원 레코드 id")
    granted_by_id: Optional[int] = Field(None, description="부여한 사용자 id")

    class Meta:
        model = LeaveGrant
        fields = ("id", "days", "reason", "granted_on", "created_at")
