from datetime import datetime
from typing import Literal, Optional

from ninja import Schema
from pydantic import Field


class MailAccountUpsertSchema(Schema):
    username: str
    app_password: str
    provider: str = "daum"


class MailAttachmentLimitsSchema(Schema):
    max_count: int
    max_total_bytes: int


class MailAccountResponseSchema(Schema):
    configured: bool
    provider: str
    username: str
    username_masked: str
    is_verified: bool
    last_verified_at: Optional[datetime] = None
    last_error: str = ""
    notify_importances: list[str]
    attachment_limits: MailAttachmentLimitsSchema


class MailNotifySchema(Schema):
    importances: list[str]


class MailMessageListItemSchema(Schema):
    uid: str
    folder: str
    subject: str
    sender: str
    to: str = ""
    date: Optional[str] = None
    flags: list[str]
    snippet: str


class MailAttachmentSchema(Schema):
    part_id: str
    filename: str
    content_type: str
    size: int
    inline: bool
    content_id: Optional[str] = None


class MailMessageDetailSchema(Schema):
    uid: str
    folder: str
    subject: str
    sender: str
    to: str = ""
    cc: str = ""
    date: Optional[str] = None
    flags: list[str]
    body: str
    html: str = ""
    text: str = ""
    attachments: list[MailAttachmentSchema] = []


class MailAttachmentRefSchema(Schema):
    """서버가 이미 가진 파일을 가리킵니다."""

    source: Literal["mail", "document"] = Field(
        description="mail은 내 메일함에 있는 메일의 첨부, document는 회사 문서함 파일"
    )
    uid: Optional[str] = Field(None, description="source가 mail일 때 메일 uid")
    folder: str = Field("INBOX", description="source가 mail일 때 메일 폴더")
    part_id: Optional[str] = Field(
        None, description="source가 mail일 때 메일 상세 attachments의 part_id"
    )
    workspace_id: Optional[int] = Field(None, description="source가 document일 때 워크스페이스 id")
    file_id: Optional[int] = Field(None, description="source가 document일 때 문서 파일 id")


class MailReplyTargetSchema(Schema):
    uid: str = Field(description="답장할 원본 메일의 uid")
    folder: str = Field("INBOX", description="원본 메일이 있는 폴더. 보낸편지함은 sent")


class MailReplyDraftRequestSchema(Schema):
    folder: str = Field("INBOX", description="원본 메일이 있는 폴더. 보낸편지함은 sent")
    instruction: str = Field("", max_length=2000, description="답장에 담을 내용. 비우면 원본만 보고 씁니다.")
    reply_all: bool = Field(False, description="true면 원본의 받는 사람과 참조도 cc에 넣습니다.")
    model: str = Field("", description="언어 모델 id. 비우면 사용자가 고른 모델")


class MailReplyDraftSchema(Schema):
    to: list[str]
    cc: list[str]
    subject: str
    body: str
    in_reply_to: MailReplyTargetSchema


class MailSentAttachmentSchema(Schema):
    filename: str
    content_type: str
    size: int


class MailSendSchema(Schema):
    to: list[str]
    subject: str
    body: str
    cc: Optional[list[str]] = None
    bcc: Optional[list[str]] = None
    attachments: list[MailAttachmentRefSchema] = Field(
        default_factory=list,
        description="받은 메일의 첨부나 문서함 파일. 최대 20개, 합계 25MB",
    )
    in_reply_to: Optional[MailReplyTargetSchema] = Field(
        None, description="답장이면 원본 메일. In-Reply-To와 References 머리글을 넣습니다."
    )


class MailSendResponseSchema(Schema):
    sender: str
    to: list[str]
    cc: list[str]
    bcc: list[str]
    subject: str
    attachments: list[MailSentAttachmentSchema] = []
    saved_to_sent: bool = Field(False, description="보낸편지함에 사본이 있으면 true")
