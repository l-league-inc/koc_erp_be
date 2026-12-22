import datetime as dt
from typing import Literal, Optional

from ninja import Field, ModelSchema, Schema

from leave.schema import LeaveBalanceSchema
from mail.models import MailMessage
from workspace.models import RecordActivity


class OnLeaveSchema(Schema):
    employee_id: int = Field(description="임직원 레코드 id")
    employee_title: str = Field(description="임직원 이름")
    record_id: int = Field(description="휴가 레코드 id")
    leave_type: str = Field("", description="휴가유형")
    start_date: Optional[dt.date] = Field(None, description="시작일")
    end_date: Optional[dt.date] = Field(None, description="종료일. 비어 있던 휴가는 시작일과 같습니다.")


class AttendanceSummarySchema(Schema):
    employee_count: int = Field(description="퇴사자를 뺀 임직원 수(휴직 포함)")
    clocked_in_count: int = Field(description="오늘 출근한 인원. 퇴근한 사람도 셉니다.")
    working_count: int = Field(description="오늘 출근하고 아직 퇴근하지 않은 인원")
    on_leave_count: int = Field(description="오늘 승인된 휴가 중인 인원")
    on_leave: list[OnLeaveSchema] = Field(description="오늘 휴가 중인 임직원")


class FormsBreakdownSchema(Schema):
    leave: int = Field(description="승인 대기 휴가")
    expense: int = Field(description="승인 대기 지출 신청서")
    trip: int = Field(0, description="승인 대기 출장 신청")
    trip_cancel: int = Field(0, description="승인 대기 출장 취소 요청")


class PendingItemSchema(Schema):
    key: Literal["forms", "workbot_runs", "after_service", "purchase_requests"] = Field(
        description="항목 키"
    )
    label: str = Field(description="항목 이름")
    description: str = Field(description="항목 설명")
    count: int = Field(description="건수")
    breakdown: Optional[FormsBreakdownSchema] = Field(None, description="forms 항목만: 휴가·지출·출장 건수")


class PendingSchema(Schema):
    total: int = Field(description="확인이 필요한 항목 총 건수")
    items: list[PendingItemSchema] = Field(description="항목별 건수")


class DashboardSummarySchema(Schema):
    date: dt.date = Field(description="기준일(서버 기준 오늘)")
    is_manager: bool = Field(description="관리자·소유자면 true")
    attendance: AttendanceSummarySchema = Field(description="출근·휴가 인원")
    pending: PendingSchema = Field(description="확인이 필요한 항목")


class DashboardActivitySchema(ModelSchema):
    actor_id: Optional[int] = Field(None, description="한 사용자 id")
    actor_name: str = Field("", description="한 사용자 이름")
    record_id: int = Field(description="레코드 id")
    record_title: str = Field(description="레코드 제목")
    database_id: int = Field(description="데이터베이스 id")
    database_slug: str = Field(description="데이터베이스 키")
    database_name: str = Field(description="데이터베이스 이름")

    class Meta:
        model = RecordActivity
        fields = ("id", "action", "source", "created_at")


class LeaveTotalsSchema(Schema):
    total_days: float = Field(description="총연차 합계")
    used_days: float = Field(description="사용 합계")
    pending_days: float = Field(description="승인 대기 합계")
    remaining_days: float = Field(description="잔여 합계")


class DashboardLeaveSchema(Schema):
    is_manager: bool = Field(description="관리자·소유자면 true")
    mine: Optional[LeaveBalanceSchema] = Field(None, description="본인 연차. 임직원 기록이 없으면 null")
    employees: list[LeaveBalanceSchema] = Field(description="관리자만: 퇴사자를 뺀 전체 임직원 연차")
    totals: Optional[LeaveTotalsSchema] = Field(None, description="관리자만: 전체 합계")
    low_remaining: list[LeaveBalanceSchema] = Field(description="관리자만: 잔여 3일 미만 임직원")


class MemberMailSchema(Schema):
    user_id: int = Field(description="사용자 id")
    name: str = Field(description="사용자 이름")
    today_count: int = Field(description="오늘 받은 메일 수")
    urgent_count: int = Field(description="오늘 받은 긴급 메일 수")
    latest_subject: str = Field("", description="가장 최근 메일 제목")
    latest_at: Optional[dt.datetime] = Field(None, description="가장 최근 메일 시각")
    summary: str = Field("", description="언어 모델 요약(최근 24시간). 없으면 빈 문자열")


class UrgentMailSchema(ModelSchema):
    user_id: int = Field(description="받은 사용자 id")
    user_name: str = Field(description="받은 사용자 이름")

    class Meta:
        model = MailMessage
        fields = ("id", "uid", "folder", "subject", "sender", "sent_at", "snippet")


class DashboardMailSchema(Schema):
    date: dt.date = Field(description="기준일")
    overall_summary: Optional[str] = Field(None, description="팀 전체 메일 요약. 요약에 실패했고 이전 요약도 없으면 null")
    summary_stale: bool = Field(description="요약을 새로 만들지 못해 이전 요약을 돌려줬으면 true")
    summary_generated_at: Optional[dt.datetime] = Field(None, description="요약을 만든 시각")
    members: list[MemberMailSchema] = Field(description="메일 계정이 연결된 멤버별 요약")
    urgent: list[UrgentMailSchema] = Field(description="최근 7일 긴급 메일(최신순, 최대 20건)")
