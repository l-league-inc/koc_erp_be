from datetime import datetime
from typing import Literal, Optional

from django.contrib.auth import get_user_model
from ninja import ModelSchema, Schema
from pydantic import Field

from mail.models import RepresentativeMailAccount


class MailAccountUpsertSchema(Schema):
    username: str
    app_password: str
    provider: str = "daum"


class MailAttachmentLimitsSchema(Schema):
    max_count: int
    max_total_bytes: int


class RepresentativeOptionSchema(Schema):
    workspace_id: int = Field(description="발송 요청의 workspace_id에 넣는 값")
    workspace_name: str
    address: str = Field(description="받는 사람에게 보이는 대표 주소")
    sender_name: str


class RepresentativeSenderSchema(ModelSchema):
    class Meta:
        model = get_user_model()
        fields = ["id", "name", "email"]


class RepresentativeMailAccountSchema(ModelSchema):
    workspace_id: int
    senders: list[RepresentativeSenderSchema] = Field(
        description="관리자가 발송 권한을 준 직원. 소유자와 관리자는 여기에 없어도 보냅니다"
    )

    class Meta:
        model = RepresentativeMailAccount
        fields = [
            "provider",
            "address",
            "sender_name",
            "username",
            "smtp_host",
            "smtp_port",
            "imap_host",
            "is_verified",
            "last_verified_at",
            "last_error",
        ]


class RepresentativeMailAccountSaveSchema(Schema):
    provider: Literal["daum", "naver", "custom"] = Field(
        "custom", description="custom은 회사 도메인 메일이고 smtp_host와 imap_host가 필요합니다"
    )
    address: str = Field(max_length=254, description="받는 사람에게 보이는 보내는 주소")
    sender_name: str = Field("", max_length=100, description="받는 사람에게 보이는 이름")
    username: str = Field("", max_length=255, description="메일 로그인 아이디. 비우면 address")
    app_password: str = Field(
        "", description="앱 비밀번호. 이미 등록했고 서버와 로그인 아이디가 그대로면 비워도 됩니다"
    )
    smtp_host: str = Field("", max_length=253)
    smtp_port: Literal[465, 587] = Field(465, description="465는 SSL, 587은 STARTTLS")
    imap_host: str = Field("", max_length=253, description="993(SSL)로 접속합니다")
    sender_ids: Optional[list[int]] = Field(
        None, description="발송 권한을 줄 멤버의 사용자 id 전체. 빼면 그대로 두고, 빈 배열이면 모두 거둡니다"
    )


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
    representatives: list[RepresentativeOptionSchema] = Field(
        default_factory=list, description="내가 보낼 수 있는 회사 대표 메일. 없으면 빈 배열"
    )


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


class MailSearchResponseSchema(Schema):
    items: list[MailMessageListItemSchema] = Field(description="조건이 모두 맞는 메일. 최근 순")
    next_before_uid: Optional[int] = Field(
        None,
        description="아직 보지 않은 메일이 있으면 다음 요청의 before_uid로 넣는 값. null이면 끝까지 찾은 것입니다",
    )


class MailAttachmentSchema(Schema):
    part_id: str
    filename: str
    content_type: str
    size: int
    inline: bool
    content_id: Optional[str] = None


class MailAttachmentLinkSchema(Schema):
    url: str = Field(description="로그인 없이 파일을 받는 주소. 가진 사람은 누구나 받을 수 있습니다")
    expires_in: int = Field(description="링크를 쓸 수 있는 시간(초)")
    filename: str = Field(description="저장할 파일 이름. 파일 이름에 쓸 수 없는 글자와 따옴표는 _로 바꿉니다")
    content_type: str
    size: int = Field(description="바이트 수")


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

    source: Literal["mail", "document", "upload"] = Field(
        description=(
            "mail은 내 메일함에 있는 메일의 첨부, document는 회사 문서함 파일, "
            "upload는 메일 업로드 링크로 PC에서 올린 임시 파일(문서함에 저장되지 않음)"
        )
    )
    uid: Optional[str] = Field(None, description="source가 mail일 때 메일 uid")
    folder: str = Field("INBOX", description="source가 mail일 때 메일 폴더")
    part_id: Optional[str] = Field(
        None, description="source가 mail일 때 메일 상세 attachments의 part_id"
    )
    workspace_id: Optional[int] = Field(None, description="source가 document일 때 워크스페이스 id")
    file_id: Optional[int] = Field(None, description="source가 document일 때 문서 파일 id")
    upload_key: Optional[str] = Field(
        None, description="source가 upload일 때 업로드 링크의 upload_key. 그 링크로 올린 파일을 모두 붙입니다."
    )
    upload_id: Optional[int] = Field(
        None, description="source가 upload일 때 파일 하나만 붙이려면 그 파일의 id(mail_uploads의 id)"
    )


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


class MailSenderSchema(Schema):
    """보내는 계정을 고르는 값입니다. 메일·견적서 발송이 함께 씁니다."""

    send_as: Literal["me", "representative"] = Field(
        "me", description="me는 본인 메일 계정, representative는 회사 대표 메일"
    )
    workspace_id: Optional[int] = Field(
        None,
        description="send_as가 representative일 때 대표 메일의 워크스페이스. 보낼 수 있는 대표 메일이 하나면 비워도 됩니다",
    )


class MailSendSchema(MailSenderSchema):
    to: list[str]
    subject: str
    body: str
    cc: Optional[list[str]] = None
    bcc: Optional[list[str]] = None
    attachments: list[MailAttachmentRefSchema] = Field(
        default_factory=list,
        description="받은 메일의 첨부, 문서함 파일, PC에서 올린 임시 파일. 최대 20개, 합계 25MB",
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
    sent_folder: str = Field("", description="사본을 넣은 보낸편지함 폴더 이름. 저장하지 못했으면 빈 문자열")
    sent_error: str = Field("", description="보낸편지함에 저장하지 못한 이유. 저장했으면 빈 문자열")


class MailFolderSchema(Schema):
    name: str = Field(description="폴더 이름. 메일 목록의 folder로 그대로 넘깁니다")
    role: str = Field(
        description="inbox 받은편지함, sent 보낸편지함(발송 사본을 넣는 폴더), drafts, trash, junk, 그 밖은 빈 문자열"
    )
    selectable: bool = Field(description="false면 하위 폴더만 담는 폴더라 열 수 없습니다")
    flags: list[str] = Field(description="서버가 준 표시(소문자). 예: sent, haschildren")


class MailUploadLinkSchema(Schema):
    upload_key: str = Field(description="발송 attachments에 {source: upload, upload_key}로 넣는 값")
    url: str = Field(description="사용자가 브라우저로 열어 PC 파일을 고르는 주소")
    direct_url: str = Field(description="multipart의 file 하나를 바로 보내는 주소. 파일마다 한 번씩 보냅니다")
    expires_in: int = Field(description="링크로 올릴 수 있는 시간(초)")
    keep_seconds: int = Field(description="올린 파일을 붙일 수 있는 시간(초). 지나면 지웁니다")
    max_count: int = Field(description="한 링크로 올릴 수 있는 파일 수")
    max_total_bytes: int = Field(description="한 링크로 올릴 수 있는 합계 바이트")


class MailUploadSchema(Schema):
    id: int = Field(description="발송 attachments의 upload_id로 이 파일만 붙일 수 있습니다")
    upload_key: str
    filename: str
    content_type: str
    size: int
    created_at: datetime
    expires_at: datetime = Field(description="이 시각이 지나면 붙일 수 없습니다")
