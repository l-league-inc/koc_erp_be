from django.db import models
from django.utils import timezone
from common.models import CommonModel


class Notice(CommonModel):
    """Notice Model Definition"""

    class TypeChoices(models.TextChoices):
        notice = ("notice", "공지")
        event = ("event", "이벤트")
        urgent = ("urgent", "긴급공지")

    class RenderChoices(models.TextChoices):
        editor = ("editor", "에디터")
        url = ("url", "URL")

    title = models.CharField(max_length=300, help_text="제목")
    content = models.TextField(help_text="내용 또는 url")
    user = models.ForeignKey(
        "user.User",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        help_text="작성자",
    )
    hidden = models.BooleanField(default=False, help_text="비공개 여부")
    type = models.CharField(
        max_length=10,
        choices=TypeChoices.choices,
        default=TypeChoices.notice,
        help_text="공지 타입",
    )
    render = models.CharField(
        max_length=10,
        choices=RenderChoices.choices,
        default=RenderChoices.editor,
        help_text="렌더링 방식",
    )
    view_count = models.PositiveIntegerField(default=0, help_text="조회수")
    is_notification_sent = models.BooleanField(
        default=False, help_text="알림 전송 여부"
    )

    is_pinned = models.BooleanField(default=False, help_text="맨 위 고정 여부")
    send_notification = models.BooleanField(
        default=True, help_text="공개할 때 전 직원에게 알림을 보낼지 여부"
    )
    require_confirm = models.BooleanField(
        default=False, help_text="'확인했어요'를 받을지 여부"
    )
    published_at = models.DateTimeField(
        null=True, blank=True, db_index=True, help_text="처음 공개한 시각"
    )

    def save(self, *args, **kwargs) -> None:
        # 처음 공개될 때 한 번만 기록합니다. 숨겼다가 다시 공개해도 바꾸지 않습니다.
        if not self.hidden and self.published_at is None:
            self.published_at = timezone.now()
            if kwargs.get("update_fields") is not None:
                kwargs["update_fields"] = {*kwargs["update_fields"], "published_at"}
        super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.type} - {self.title}"


class NoticeRead(CommonModel):
    """공지를 읽은 사용자 기록입니다. 읽은 시각은 created_at입니다."""

    notice = models.ForeignKey(
        Notice,
        on_delete=models.CASCADE,
        related_name="reads",
        help_text="공지",
    )
    user = models.ForeignKey(
        "user.User",
        on_delete=models.CASCADE,
        related_name="notice_reads",
        help_text="읽은 사용자",
    )

    class Meta(CommonModel.Meta):
        constraints = [
            models.UniqueConstraint(
                fields=["notice", "user"],
                condition=models.Q(deleted_at__isnull=True),
                name="unique_notice_read",
            )
        ]

    def __str__(self) -> str:
        return f"{self.notice_id}:{self.user_id}"
