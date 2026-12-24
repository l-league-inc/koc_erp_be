from datetime import date
from typing import Literal, Optional

from ninja import ModelSchema, Schema
from pydantic import Field

from repair.models import RepairStatement, RepairStockMovement

PartAction = Literal["교체", "수정"]


class PartInput(Schema):
    name: str = Field(..., description="구분 칸에 적을 부품명. 서류에는 입력한 그대로 나옵니다")
    action: PartAction = Field("교체", description="교체만 재고에서 차감합니다")
    work: str = Field(
        "",
        description="점검 및 조치 내용. 교체이고 비어 있으면 예시 문구를 씁니다. 수정이면 필수입니다",
    )
    qty: int = Field(1, description="교체 수량. 1 이상")
    note: str = Field("", description="비고")
    item_id: Optional[int] = Field(
        None, description="차감할 재고(inventory) 레코드 id. 비우면 부품명으로 찾습니다"
    )


class DeviceInput(Schema):
    serial: str
    parts: list[PartInput]


class RepairDraft(Schema):
    client: str
    department: str
    product_name: str = "레저파워"
    product_code: str = "ESLP440P"
    received_on: date
    completed_on: date
    devices: list[DeviceInput]


class RepairPreviewRequest(Schema):
    workspace_id: int
    draft: RepairDraft


class RepairInstructionSchema(Schema):
    workspace_id: int
    instruction: str
    model: str = ""


class RepairIssueSchema(Schema):
    workspace_id: int
    request_id: str = Field(
        ...,
        min_length=8,
        max_length=64,
        description="발급 한 건마다 새로 만드는 번호(UUID). 같은 번호로 다시 보내면 재고를 또 빼지 않고 기존 발급 건을 돌려줍니다",
    )
    draft: RepairDraft
    after_service_id: Optional[int] = Field(
        None, description="함께 갱신할 A/S(after_service) 레코드 id"
    )
    allow_shortage: bool = Field(
        False, description="부족 안내를 사용자가 확인했을 때만 true. 재고는 0까지만 빠집니다"
    )


class RepairSendSchema(Schema):
    send_as: Literal["me", "representative"] = Field(
        "me", description="me는 본인 메일 계정, representative는 이 수리내역서 워크스페이스의 회사 대표 메일"
    )
    to: list[str]
    subject: str = ""
    body: str = ""
    cc: list[str] = []
    bcc: list[str] = []


class StockLineSchema(Schema):
    item_id: int
    item_title: str
    required: float
    current: Optional[float] = Field(None, description="현재고. 칸이 비어 있으면 null")
    deducted: float = Field(..., description="발급하면 빠질 수량")
    shortage: float
    remaining: Optional[float] = Field(None, description="발급 후 현재고")


class UnmatchedPartSchema(Schema):
    serial: str
    name: str


class RepairPreviewSchema(Schema):
    filename: str
    content_type: str
    draft: RepairDraft
    stock: list[StockLineSchema]
    unmatched: list[UnmatchedPartSchema] = Field(
        ..., description="재고 품목을 정하지 못한 교체 부품. item_id를 골라야 발급할 수 있습니다"
    )
    docx_base64: str


class StockShortageSchema(Schema):
    detail: str
    shortages: list[StockLineSchema]


class RepairMovementSchema(ModelSchema):
    required: float
    deducted: float
    shortage: float

    class Meta:
        model = RepairStockMovement
        fields = ["id", "item", "item_title", "required", "deducted", "shortage"]


class RepairStatementSchema(ModelSchema):
    draft: RepairDraft
    issued_by_name: str = ""
    cancelled_by_name: str = ""
    movements: list[RepairMovementSchema]

    class Meta:
        model = RepairStatement
        fields = [
            "id",
            "workspace",
            "document_no",
            "status",
            "after_service",
            "cancelled_at",
            "created_at",
        ]

    @staticmethod
    def resolve_issued_by_name(obj) -> str:
        return str(getattr(obj.issued_by, "name", "") or "")

    @staticmethod
    def resolve_cancelled_by_name(obj) -> str:
        return str(getattr(obj.cancelled_by, "name", "") or "")


class RepairStatementListSchema(Schema):
    count: int
    page: int
    page_size: int
    data: list[RepairStatementSchema]


class RepairPdfSchema(Schema):
    filename: str
    content_type: str
    pdf_base64: str


class RepairSendResultSchema(Schema):
    sender: str
    to: list[str]
    cc: list[str]
    bcc: list[str]
    subject: str
    filename: str
