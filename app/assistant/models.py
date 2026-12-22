from django.conf import settings
from django.db import models

from common.models import CommonModel


class AgentSession(CommonModel):
    """앱 안 업무 대화입니다."""

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="agent_sessions",
        help_text="사용자",
    )
    workspace = models.ForeignKey(
        "workspace.Workspace",
        on_delete=models.CASCADE,
        related_name="agent_sessions",
        help_text="워크스페이스",
    )
    database_slug = models.SlugField(
        max_length=50,
        blank=True,
        default="",
        help_text="비어 있으면 전체 영역",
    )
    guide_skill = models.CharField(
        max_length=50,
        blank=True,
        default="",
        help_text="업무 가이드: 마지막으로 처리 중이던 고정 스킬. 비어 있으면 없음",
    )
    guide_collected = models.JSONField(
        default=dict,
        blank=True,
        help_text="업무 가이드: 지금까지 파악한 값 {속성 slug: 값}",
    )
    guide_asking = models.JSONField(
        default=list,
        blank=True,
        help_text="업무 가이드: 마지막 답변에서 되물은 항목 slug 목록",
    )

    def __str__(self) -> str:
        return f"{self.user_id}:{self.workspace_id}"


class AgentMessage(CommonModel):
    """대화 메시지입니다."""

    class Role(models.TextChoices):
        USER = ("user", "사용자")
        ASSISTANT = ("assistant", "도우미")

    session = models.ForeignKey(
        AgentSession,
        on_delete=models.CASCADE,
        related_name="messages",
        help_text="대화",
    )
    role = models.CharField(max_length=20, choices=Role.choices, help_text="역할")
    content = models.TextField(help_text="본문")

    def __str__(self) -> str:
        return f"{self.session_id}:{self.role}"


class ProposedAction(CommonModel):
    """확정 전에 멈춰 둔 레코드·스킬·메일·견적서·수리내역서 초안입니다."""

    class Kind(models.TextChoices):
        CREATE_RECORD = ("create_record", "레코드 생성")
        UPDATE_RECORD = ("update_record", "레코드 수정")
        CREATE_SKILL = ("create_skill", "스킬 생성")
        UPDATE_SKILL = ("update_skill", "스킬 수정")
        SEND_MAIL = ("send_mail", "메일 발송")
        CREATE_ESTIMATE = ("create_estimate", "견적서 작성")
        CREATE_REPAIR = ("create_repair", "수리내역서 발급")

    class Status(models.TextChoices):
        PENDING = ("pending", "대기")
        CONFIRMED = ("confirmed", "확정")
        REJECTED = ("rejected", "거절")

    session = models.ForeignKey(
        AgentSession,
        on_delete=models.CASCADE,
        related_name="proposed_actions",
        help_text="대화",
    )
    kind = models.CharField(max_length=20, choices=Kind.choices, help_text="동작")
    status = models.CharField(
        max_length=20,
        choices=Status.choices,
        default=Status.PENDING,
        help_text="상태",
    )
    payload = models.JSONField(default=dict, help_text="적용할 내용")
    result = models.JSONField(default=dict, blank=True, help_text="확정 결과")

    def __str__(self) -> str:
        return f"{self.session_id}:{self.kind}:{self.status}"


class Skill(CommonModel):
    """워크스페이스 업무 대화 스킬입니다. 고정 스킬은 파일이며 이 테이블에 없습니다."""

    workspace = models.ForeignKey(
        "workspace.Workspace",
        on_delete=models.CASCADE,
        related_name="skills",
        help_text="워크스페이스",
    )
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="skills",
        help_text="만든 사용자",
    )
    name = models.SlugField(max_length=50, help_text="이름")
    description = models.CharField(max_length=300, help_text="설명")
    body = models.TextField(help_text="절차")
    enabled = models.BooleanField(default=True, help_text="활성")

    class Meta(CommonModel.Meta):
        constraints = [
            models.UniqueConstraint(
                fields=["workspace", "name"],
                condition=models.Q(deleted_at__isnull=True),
                name="unique_skill_name",
            )
        ]

    def __str__(self) -> str:
        return self.name


class ModelPreference(models.Model):
    """사용자가 고른 업무 대화·워크봇 언어 모델입니다."""

    user = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="llm_preference",
        help_text="사용자",
    )
    model = models.CharField(max_length=64, help_text="모델 id")
    updated_at = models.DateTimeField(auto_now=True, help_text="수정일")

    def __str__(self) -> str:
        return f"{self.user_id}:{self.model}"


class Workbot(CommonModel):
    """저장된 지시로 반복 실행하는 워크봇입니다."""

    workspace = models.ForeignKey(
        "workspace.Workspace",
        on_delete=models.CASCADE,
        related_name="workbots",
        help_text="워크스페이스",
    )
    owner = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="workbots",
        help_text="만든 사용자",
    )
    name = models.CharField(max_length=100, help_text="이름")
    description = models.TextField(blank=True, default="", help_text="설명")
    instruction = models.TextField(blank=True, default="", help_text="원문 지시")
    spec = models.JSONField(default=dict, help_text="실행 명세")
    schedule = models.CharField(max_length=100, help_text="크론 일정")
    enabled = models.BooleanField(default=True, help_text="활성")
    database_slug = models.SlugField(max_length=50, help_text="대상 영역")
    estimated_minutes = models.PositiveIntegerField(default=0, help_text="1회 예상 분")
    write_source = models.CharField(
        max_length=10,
        default="user",
        help_text="예약 실행이 레코드를 쓸 때의 출처(user, mcp). MCP로 만들거나 고친 봇은 mcp로 써서 멤버 규칙을 따릅니다.",
    )
    next_run_at = models.DateTimeField(null=True, blank=True, help_text="다음 실행")
    last_run_at = models.DateTimeField(null=True, blank=True, help_text="마지막 실행")

    class Meta(CommonModel.Meta):
        indexes = [
            models.Index(fields=["enabled", "next_run_at"], name="workbot_due_idx"),
        ]

    def __str__(self) -> str:
        return self.name


class WorkbotRun(CommonModel):
    """워크봇 실행 결과입니다."""

    class Status(models.TextChoices):
        RUNNING = ("running", "실행 중")
        SUCCESS = ("success", "성공")
        WAITING = ("waiting", "확인 대기")
        FAILED = ("failed", "실패")

    workbot = models.ForeignKey(
        Workbot,
        on_delete=models.CASCADE,
        related_name="runs",
        help_text="워크봇",
    )
    status = models.CharField(max_length=20, choices=Status.choices, help_text="상태")
    summary = models.TextField(blank=True, default="", help_text="요약")
    record_ids = models.JSONField(default=list, help_text="연결된 레코드")
    payload = models.JSONField(default=dict, blank=True, help_text="확인 대기 내용")
    step_total = models.PositiveSmallIntegerField(default=0, help_text="전체 단계 수")
    step_index = models.PositiveSmallIntegerField(
        default=0,
        help_text="지금 단계 순번(1부터). 0은 시작 전, 끝나면 전체 단계 수",
    )
    step_name = models.CharField(max_length=100, blank=True, default="", help_text="지금 단계 이름")
    result = models.JSONField(
        default=dict,
        blank=True,
        help_text="구조화한 결과 {summary, columns, items, needs_review, follow_ups}",
    )

    def __str__(self) -> str:
        return f"{self.workbot_id}:{self.status}"


class WorkbotChatMessage(CommonModel):
    """워크봇 대화방 메시지입니다. 사용자·워크스페이스마다 따로 쌓입니다."""

    class Role(models.TextChoices):
        USER = ("user", "사용자")
        ASSISTANT = ("assistant", "워크봇")

    class Decision(models.TextChoices):
        RUN = ("run", "기존 워크봇 실행")
        SELECT = ("select", "기존 워크봇 안내")
        DRAFT = ("draft", "새 워크봇 초안")
        REPLY = ("reply", "답만 함")

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="workbot_chat_messages",
        help_text="대화방 주인",
    )
    workspace = models.ForeignKey(
        "workspace.Workspace",
        on_delete=models.CASCADE,
        related_name="workbot_chat_messages",
        help_text="워크스페이스",
    )
    role = models.CharField(max_length=20, choices=Role.choices, help_text="역할")
    content = models.TextField(help_text="본문")
    decision = models.CharField(
        max_length=20,
        choices=Decision.choices,
        blank=True,
        default="",
        help_text="워크봇 답의 처리. 사용자 메시지는 비어 있음",
    )
    workbot = models.ForeignKey(
        Workbot,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="chat_messages",
        help_text="고른 워크봇",
    )
    run = models.ForeignKey(
        WorkbotRun,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="chat_messages",
        help_text="이 메시지로 시작한 실행",
    )
    draft = models.JSONField(null=True, blank=True, help_text="새 워크봇 초안(저장 전)")

    class Meta(CommonModel.Meta):
        indexes = [
            models.Index(fields=["user", "workspace", "id"], name="workbot_chat_user_idx"),
        ]

    def __str__(self) -> str:
        return f"{self.user_id}:{self.role}"
