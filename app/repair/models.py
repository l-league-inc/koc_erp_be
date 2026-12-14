from django.conf import settings
from django.db import models

from common.models import CommonModel


class RepairStatement(CommonModel):
    """발급한 수리내역서입니다. 발급할 때 교체 부품이 재고에서 빠집니다."""

    class Status(models.TextChoices):
        ISSUED = ("issued", "발급")
        CANCELLED = ("cancelled", "취소")

    workspace = models.ForeignKey(
        "workspace.Workspace",
        on_delete=models.CASCADE,
        related_name="repair_statements",
        help_text="워크스페이스",
    )
    request_id = models.CharField(max_length=64, help_text="중복 발급을 막는 요청 번호")
    document_no = models.CharField(max_length=100, help_text="문서번호")
    status = models.CharField(
        max_length=20, choices=Status.choices, default=Status.ISSUED, help_text="상태"
    )
    draft = models.JSONField(help_text="발급한 내용")
    issued_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        related_name="issued_repair_statements",
        help_text="발급자",
    )
    cancelled_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="cancelled_repair_statements",
        help_text="취소자",
    )
    cancelled_at = models.DateTimeField(null=True, blank=True, help_text="취소 일시")
    after_service = models.ForeignKey(
        "workspace.Record",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="repair_statements",
        help_text="연결한 A/S 접수 건",
    )
    after_service_before = models.JSONField(
        default=dict, blank=True, help_text="발급 전 A/S 값"
    )
    after_service_after = models.JSONField(
        default=dict, blank=True, help_text="발급하며 적은 A/S 값"
    )

    class Meta(CommonModel.Meta):
        constraints = [
            models.UniqueConstraint(
                fields=["workspace", "request_id"], name="unique_repair_request_id"
            ),
            models.UniqueConstraint(
                fields=["workspace", "document_no"], name="unique_repair_document_no"
            ),
        ]

    def __str__(self) -> str:
        return self.document_no


class RepairStockMovement(CommonModel):
    """수리내역서 한 건이 품목 하나에서 뺀 수량입니다."""

    statement = models.ForeignKey(
        RepairStatement,
        on_delete=models.CASCADE,
        related_name="movements",
        help_text="수리내역서",
    )
    item = models.ForeignKey(
        "workspace.Record",
        on_delete=models.SET_NULL,
        null=True,
        related_name="repair_movements",
        help_text="재고 품목",
    )
    item_title = models.CharField(max_length=300, help_text="발급할 때의 품목명")
    required = models.DecimalField(max_digits=18, decimal_places=4, help_text="교체 수량")
    deducted = models.DecimalField(max_digits=18, decimal_places=4, help_text="실제 차감 수량")
    shortage = models.DecimalField(max_digits=18, decimal_places=4, help_text="부족 수량")

    class Meta(CommonModel.Meta):
        ordering = ["id"]

    def __str__(self) -> str:
        return f"{self.item_title} -{self.deducted}"
