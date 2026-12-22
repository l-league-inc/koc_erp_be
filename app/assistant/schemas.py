from datetime import datetime
from typing import Any, Optional

from ninja import Schema

from mail.schema import MailSentAttachmentSchema


class SessionCreateSchema(Schema):
    workspace_id: int
    database_slug: str = ""


class SessionResponseSchema(Schema):
    id: int
    workspace_id: int
    database_slug: str
    created_at: datetime
    updated_at: datetime


class SessionListItemSchema(SessionResponseSchema):
    preview: str


class MessageCreateSchema(Schema):
    content: str
    model: str = ""


class ModelOptionSchema(Schema):
    id: str
    provider: str
    name: str
    description: str


class ModelListSchema(Schema):
    selected: str
    models: list[ModelOptionSchema]


class ModelSelectSchema(Schema):
    model: str


class MessageResponseSchema(Schema):
    id: int
    role: str
    content: str
    created_at: datetime


class ProposedActionResponseSchema(Schema):
    id: int
    kind: str
    status: str
    payload: dict
    result: dict


class GuideStateSchema(Schema):
    """업무 가이드 패널 상태입니다."""

    skill: Optional[str] = None
    collected: dict[str, Any] = {}
    asking: list[str] = []


class SessionDetailSchema(SessionResponseSchema, GuideStateSchema):
    messages: list[MessageResponseSchema]
    proposed_actions: list[ProposedActionResponseSchema]


class MessageResultSchema(GuideStateSchema):
    message: MessageResponseSchema
    proposed_actions: list[ProposedActionResponseSchema]


class ConfirmSchema(Schema):
    action_ids: list[int]


class ConfirmedRecordSchema(Schema):
    action_id: int
    record_id: int
    database_id: int
    title: str


class ConfirmedSkillSchema(Schema):
    action_id: int
    skill_id: int
    name: str


class ConfirmedMailSchema(Schema):
    action_id: int
    sender: str
    to: list[str]
    cc: list[str]
    bcc: list[str]
    subject: str
    attachments: list[MailSentAttachmentSchema] = []


class ConfirmedEstimateSchema(Schema):
    action_id: int
    filename: str
    content_type: str
    supply_amount: int
    vat: int
    total: int
    draft: dict
    docx_base64: str


class ConfirmedRepairSchema(Schema):
    action_id: int
    statement_id: int
    document_no: str
    stock: list[dict]


class ConfirmResultSchema(Schema):
    message: MessageResponseSchema
    proposed_actions: list[ProposedActionResponseSchema]
    records: list[ConfirmedRecordSchema]
    skills: list[ConfirmedSkillSchema]
    mails: list[ConfirmedMailSchema] = []
    estimates: list[ConfirmedEstimateSchema] = []
    repairs: list[ConfirmedRepairSchema] = []


class SkillCreateSchema(Schema):
    workspace_id: int
    name: str
    description: str
    body: str
    enabled: bool = True


class SkillUpdateSchema(Schema):
    description: Optional[str] = None
    body: Optional[str] = None
    enabled: Optional[bool] = None


class SkillResponseSchema(Schema):
    id: Optional[int] = None
    workspace_id: int
    name: str
    description: str
    body: str
    source: str
    enabled: bool
    created_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None


class WorkbotWriteSchema(Schema):
    workspace_id: int
    name: str
    description: str = ""
    instruction: str = ""
    spec: dict
    schedule: str
    enabled: bool = True
    database_slug: str
    estimated_minutes: int = 0


class WorkbotUpdateSchema(Schema):
    name: Optional[str] = None
    description: Optional[str] = None
    instruction: Optional[str] = None
    spec: Optional[dict] = None
    schedule: Optional[str] = None
    enabled: Optional[bool] = None
    database_slug: Optional[str] = None
    estimated_minutes: Optional[int] = None


class WorkbotResponseSchema(Schema):
    id: int
    workspace_id: int
    owner_id: int
    name: str
    description: str
    instruction: str
    spec: dict
    schedule: str
    enabled: bool
    database_slug: str
    estimated_minutes: int
    next_run_at: Optional[datetime]
    last_run_at: Optional[datetime]
    created_at: datetime
    updated_at: datetime


class WorkbotDraftSchema(Schema):
    workspace_id: int
    instruction: str
    model: str = ""


class WorkbotDraftResponseSchema(Schema):
    name: str
    description: str
    instruction: str
    database_slug: str
    schedule: str
    estimated_minutes: int
    spec: dict[str, Any]


class WorkbotResultColumnSchema(Schema):
    key: str
    label: str


class WorkbotFollowUpSchema(Schema):
    """실행 결과 뒤에 버튼 하나로 이어서 할 레코드 만들기입니다."""

    label: str
    kind: str
    database_id: int
    database_slug: str
    title: str
    values: dict[str, Any]
    done: bool = False
    record_id: Optional[int] = None


class WorkbotRunResultSchema(Schema):
    summary: str = ""
    columns: list[WorkbotResultColumnSchema] = []
    items: list[dict[str, Any]] = []
    needs_review: bool = False
    follow_ups: list[WorkbotFollowUpSchema] = []


class WorkbotRunResponseSchema(Schema):
    id: int
    workbot_id: int
    status: str
    summary: str
    record_ids: list
    payload: dict
    step_total: int = 0
    step_index: int = 0
    step_name: str = ""
    result: WorkbotRunResultSchema = WorkbotRunResultSchema()
    created_at: datetime


class WorkbotFollowUpRunSchema(Schema):
    """비워 두면 제안된 제목·값 그대로 만듭니다."""

    title: Optional[str] = None
    values: Optional[dict[str, Any]] = None


class WorkbotChatCreateSchema(Schema):
    workspace_id: int
    content: str
    model: str = ""


class WorkbotChatMessageSchema(Schema):
    id: int
    workspace_id: int
    role: str
    content: str
    decision: str
    workbot_id: Optional[int] = None
    run_id: Optional[int] = None
    draft: Optional[WorkbotDraftResponseSchema] = None
    run: Optional[WorkbotRunResponseSchema] = None
    created_at: datetime


class WorkbotChatSendResponseSchema(Schema):
    user_message: WorkbotChatMessageSchema
    reply: WorkbotChatMessageSchema


class WorkbotChatListSchema(Schema):
    messages: list[WorkbotChatMessageSchema]
    next_before_id: Optional[int] = None


class WorkbotStatsResponseSchema(Schema):
    active_count: int
    month_run_count: int
    success_rate: float
    saved_minutes: int


class WebSearchRequestSchema(Schema):
    query: str
    max_results: Optional[int] = None
    time_range: str = ""
    include_domains: list[str] = []
    topic: str = ""


class WebSearchResultSchema(Schema):
    title: str
    url: str
    content: str
    score: Optional[float] = None


class WebSearchResponseSchema(Schema):
    query: str
    results: list[WebSearchResultSchema]
