from django.conf import settings
from django.db import models

from common.models import CommonModel


def default_notify_importances() -> list[str]:
    return ["urgent", "normal", "low"]


class UserMailAccount(CommonModel):
    """유저별 Daum 또는 Naver IMAP/SMTP 로그인 정보입니다."""

    class Provider(models.TextChoices):
        DAUM = ("daum", "Daum")
        NAVER = ("naver", "Naver")

    user = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="mail_account",
        help_text="사용자",
    )
    provider = models.CharField(
        max_length=20,
        choices=Provider.choices,
        default=Provider.DAUM,
        help_text="메일 제공자",
    )
    username = models.CharField(max_length=255, help_text="메일 로그인 아이디")
    password_encrypted = models.TextField(help_text="암호화된 앱 비밀번호")
    is_verified = models.BooleanField(default=False, help_text="연결 테스트 성공 여부")
    last_verified_at = models.DateTimeField(
        null=True,
        blank=True,
        help_text="마지막 연결 확인 시각",
    )
    last_error = models.TextField(blank=True, default="", help_text="마지막 연결 오류")
    notify_importances = models.JSONField(
        default=default_notify_importances,
        help_text="알림을 받을 중요도. urgent, normal, low",
    )
    inbox_uidvalidity = models.PositiveBigIntegerField(
        null=True,
        blank=True,
        help_text="받은편지함 UIDVALIDITY. 바뀌면 커서를 다시 잡습니다.",
    )
    inbox_last_uid = models.PositiveBigIntegerField(
        null=True,
        blank=True,
        help_text="알림을 처리한 마지막 받은편지함 UID",
    )

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["user"],
                condition=models.Q(deleted_at__isnull=True),
                name="unique_user_mail_account",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.user_id}:{self.provider}:{self.username}"


class MailMessage(CommonModel):
    """감시 스레드가 받은편지함에서 가져온 메일 머리글입니다. 본문은 앞부분만 둡니다."""

    class Importance(models.TextChoices):
        URGENT = ("urgent", "긴급")
        NORMAL = ("normal", "보통")
        LOW = ("low", "낮음")

    account = models.ForeignKey(
        UserMailAccount,
        on_delete=models.CASCADE,
        related_name="messages",
        help_text="메일 계정",
    )
    folder = models.CharField(max_length=100, default="INBOX", help_text="메일함 폴더")
    uidvalidity = models.PositiveBigIntegerField(default=0, help_text="받은편지함 UIDVALIDITY")
    uid = models.CharField(max_length=40, help_text="IMAP UID")
    subject = models.CharField(max_length=500, blank=True, default="", help_text="제목")
    sender = models.CharField(max_length=500, blank=True, default="", help_text="보낸 사람")
    sent_at = models.DateTimeField(null=True, blank=True, help_text="보낸 시각")
    snippet = models.TextField(blank=True, default="", help_text="본문 앞부분")
    importance = models.CharField(
        max_length=10,
        choices=Importance.choices,
        default=Importance.NORMAL,
        help_text="업무 중요도",
    )

    class Meta:
        ordering = ["-sent_at", "-id"]
        constraints = [
            models.UniqueConstraint(
                fields=["account", "folder", "uidvalidity", "uid"],
                name="unique_mail_message_uid",
            ),
        ]
        indexes = [
            models.Index(fields=["importance", "sent_at"], name="mail_message_importance_idx"),
            models.Index(fields=["account", "sent_at"], name="mail_message_account_idx"),
        ]

    def __str__(self) -> str:
        return f"{self.account_id}:{self.folder}:{self.uid}"


class MailDigest(CommonModel):
    """워크스페이스 멤버 메일을 언어 모델로 요약해 둔 결과입니다. 워크스페이스마다 한 줄입니다."""

    workspace = models.OneToOneField(
        "workspace.Workspace",
        on_delete=models.CASCADE,
        related_name="mail_digest",
        help_text="워크스페이스",
    )
    summary = models.JSONField(default=dict, help_text='{"overall": str, "members": [{"user_id", "summary"}]}')
    last_message_id = models.PositiveBigIntegerField(default=0, help_text="요약에 쓴 가장 최근 메일 id")
    model = models.CharField(max_length=100, blank=True, default="", help_text="요약에 쓴 언어 모델")

    def __str__(self) -> str:
        return f"{self.workspace_id}:{self.last_message_id}"


class MailUpload(CommonModel):
    """메일에 붙이려고 PC에서 올린 파일입니다. 문서함에 넣지 않고 정해진 시간이 지나면 지웁니다."""

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="mail_uploads",
        help_text="올린 사람. 이 사람의 메일에만 붙일 수 있습니다.",
    )
    upload_key = models.CharField(max_length=32, help_text="한 업로드 링크로 올린 파일을 묶는 값")
    filename = models.CharField(max_length=255, help_text="메일에 붙을 파일 이름")
    content_type = models.CharField(max_length=255, help_text="파일 형식")
    size = models.PositiveBigIntegerField(help_text="바이트 수")
    object_key = models.CharField(max_length=500, help_text="비공개 저장소 경로")
    expires_at = models.DateTimeField(db_index=True, help_text="이 시각이 지나면 붙일 수 없고 지웁니다")

    class Meta:
        ordering = ["id"]
        indexes = [
            models.Index(fields=["user", "upload_key"], name="mail_upload_key_idx"),
        ]

    def __str__(self) -> str:
        return f"{self.user_id}:{self.upload_key}:{self.filename}"


class RepresentativeMailAccount(CommonModel):
    """워크스페이스의 회사 대표 메일 계정입니다. 보내기만 하고 받은편지함은 열지 않습니다."""

    class Provider(models.TextChoices):
        DAUM = ("daum", "Daum")
        NAVER = ("naver", "Naver")
        CUSTOM = ("custom", "도메인 메일")

    workspace = models.ForeignKey(
        "workspace.Workspace",
        on_delete=models.CASCADE,
        related_name="representative_mail_accounts",
        help_text="워크스페이스. 대표 메일은 하나만 둡니다.",
    )
    provider = models.CharField(
        max_length=20, choices=Provider.choices, default=Provider.CUSTOM, help_text="메일 제공자"
    )
    address = models.EmailField(help_text="받는 사람에게 보이는 보내는 주소")
    sender_name = models.CharField(
        max_length=100, blank=True, default="", help_text="받는 사람에게 보이는 이름"
    )
    username = models.CharField(max_length=255, help_text="메일 로그인 아이디")
    password_encrypted = models.TextField(help_text="암호화된 앱 비밀번호")
    smtp_host = models.CharField(
        max_length=253, blank=True, default="", help_text="보내는 서버. 도메인 메일만 씁니다."
    )
    smtp_port = models.PositiveIntegerField(default=465, help_text="465(SSL) 또는 587(STARTTLS)")
    imap_host = models.CharField(
        max_length=253,
        blank=True,
        default="",
        help_text="보낸편지함에 사본을 넣는 서버(993 SSL). 도메인 메일만 씁니다.",
    )
    senders = models.ManyToManyField(
        settings.AUTH_USER_MODEL,
        blank=True,
        related_name="representative_mail_accounts",
        help_text="대표 메일로 보낼 수 있는 직원. 소유자와 관리자는 넣지 않아도 됩니다.",
    )
    is_verified = models.BooleanField(default=False, help_text="연결 테스트 성공 여부")
    last_verified_at = models.DateTimeField(null=True, blank=True, help_text="마지막 연결 확인 시각")
    last_error = models.TextField(blank=True, default="", help_text="마지막 연결·발송 오류")

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["workspace"],
                condition=models.Q(deleted_at__isnull=True),
                name="unique_representative_mail_account",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.workspace_id}:{self.address}"


class RepresentativeMailLog(CommonModel):
    """대표 메일로 누가 무엇을 보냈는지 남깁니다. 받는 쪽에는 대표 주소만 보이기 때문입니다."""

    class Status(models.TextChoices):
        SENT = ("sent", "발송")
        FAILED = ("failed", "실패")

    account = models.ForeignKey(
        RepresentativeMailAccount, on_delete=models.CASCADE, related_name="logs", help_text="대표 메일"
    )
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        related_name="representative_mail_logs",
        help_text="실제로 보낸 직원",
    )
    address = models.EmailField(help_text="보낼 때의 대표 주소")
    to = models.JSONField(default=list, help_text="받는 사람")
    cc = models.JSONField(default=list, help_text="참조")
    bcc = models.JSONField(default=list, help_text="숨은 참조")
    subject = models.CharField(max_length=500, blank=True, default="", help_text="제목")
    attachments = models.JSONField(default=list, help_text="첨부 파일 이름")
    status = models.CharField(max_length=10, choices=Status.choices, help_text="결과")
    error = models.TextField(blank=True, default="", help_text="실패 이유")

    class Meta:
        ordering = ["-created_at", "-id"]

    def __str__(self) -> str:
        return f"{self.address}:{self.user_id}:{self.status}"
