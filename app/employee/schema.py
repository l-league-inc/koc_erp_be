from datetime import date
from typing import Literal, Optional

from ninja import Field, Schema


class ResignSchema(Schema):
    workspace_id: int = Field(description="워크스페이스 id")
    record_id: int = Field(description="임직원 레코드 id")
    left_on: Optional[date] = Field(None, description="퇴사일 YYYY-MM-DD. 비우면 오늘")


class ReinstateSchema(Schema):
    workspace_id: int = Field(description="워크스페이스 id")
    record_id: int = Field(description="임직원 레코드 id")
    status: Literal["재직", "휴직"] = Field("재직", description="복직 후 재직상태")


class EmployeeAccountSchema(Schema):
    user_id: int = Field(description="계정 id")
    email: str = Field(description="계정 이메일")
    is_active: bool = Field(description="로그인 가능 여부. 퇴사면 false")


class EmploymentSchema(Schema):
    record_id: int = Field(description="임직원 레코드 id")
    title: str = Field(description="임직원 이름")
    employment_status: Optional[str] = Field(None, description="재직, 휴직, 퇴사. 비어 있으면 null")
    left_on: Optional[str] = Field(None, description="퇴사일 YYYY-MM-DD. 없으면 null")
    account: Optional[EmployeeAccountSchema] = Field(
        None, description="사내 이메일과 같은 계정. 이메일이 없거나 계정이 없으면 null"
    )
