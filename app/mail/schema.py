from datetime import datetime
from typing import Literal, Optional

from ninja import Schema
from pydantic import Field


class MailAccountUpsertSchema(Schema):
    username: str
    app_password: str
    provider: str = "daum"


class MailAccountResponseSchema(Schema):
    configured: bool
    provider: str
    username: str
    username_masked: str
    is_verified: bool
    last_verified_at: Optional[datetime] = None
    last_error: str = ""
    notify_importances: list[str]


class MailNotifySchema(Schema):
    importances: list[str]


class MailMessageListItemSchema(Schema):
    uid: str
    folder: str
    subject: str
    sender: str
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


class MailSendResponseSchema(Schema):
    sender: str
    to: list[str]
    cc: list[str]
    bcc: list[str]
    subject: str
    attachments: list[MailSentAttachmentSchema] = []
