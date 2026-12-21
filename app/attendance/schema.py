from typing import Literal, Optional

from ninja import Field, Schema


class AttendanceActionSchema(Schema):
    workspace_id: int = Field(description="워크스페이스 id")


class TodayTripSchema(Schema):
    record_id: int = Field(description="출장 기록 id")
    title: str = Field("", description="출장 건명")
    destination: Optional[str] = Field(None, description="출장지")
    start_date: str = Field(description="출장 시작일 YYYY-MM-DD")
    end_date: str = Field(description="출장 종료일 YYYY-MM-DD. 하루 출장이면 시작일과 같습니다")
    approval_status: Optional[str] = Field(None, description="대기 또는 승인")
    returned_at: Optional[str] = Field(
        None, description="복귀시각 YYYY-MM-DDTHH:MM:SS. 복귀 전이면 null"
    )


class AttendanceStatusSchema(Schema):
    state: Literal["none", "in", "out"] = Field(
        description="none은 출근 전, in은 출근만 됨, out은 퇴근까지 됨"
    )
    record_id: Optional[int] = Field(None, description="오늘 근무 기록 id")
    title: str = Field("", description="근무 기록 제목")
    work_date: str = Field(description="근무일 YYYY-MM-DD")
    check_in: Optional[str] = Field(None, description="출근시각 YYYY-MM-DDTHH:MM:SS")
    check_out: Optional[str] = Field(None, description="퇴근시각 YYYY-MM-DDTHH:MM:SS")
    overtime_minutes: Optional[int] = Field(None, description="신청한 야근 시간(분). 없으면 null")
    overtime_reason: Optional[str] = Field(None, description="야근 사유")
    overtime_status: Optional[str] = Field(None, description="대기, 승인, 반려. 없으면 null")
    overtime_reject_reason: Optional[str] = Field(None, description="야근 반려 사유. 없으면 null")
    employee_id: int = Field(description="임직원 레코드 id")
    employee_title: str = Field(description="임직원 이름")
    trip: Optional[TodayTripSchema] = Field(
        None,
        description="오늘이 출장기간에 드는 본인 출장(대기·승인). 없으면 null. 야근 결정 응답에서는 늘 null",
    )


class OvertimeRequestSchema(Schema):
    workspace_id: int = Field(description="워크스페이스 id")
    minutes: int = Field(description="야근 시간(분). 1 이상 720 이하")
    reason: str = Field("", description="야근 사유")


class OvertimeDecisionSchema(Schema):
    workspace_id: int = Field(description="워크스페이스 id")
    record_id: int = Field(description="근무 기록 id")
    decision: Literal["승인", "반려"] = Field(description="승인 또는 반려")
    reason: str = Field("", max_length=500, description="반려 사유. 선택이고 반려할 때만 저장합니다")
