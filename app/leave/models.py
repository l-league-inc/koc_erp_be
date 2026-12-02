from django.conf import settings
from django.db import models

from common.models import CommonModel


class LeavePolicy(CommonModel):
    """워크스페이스의 연차 부여 기준입니다. 행이 없으면 입사일 기준으로 계산합니다."""

    class Basis(models.TextChoices):
        HIRE_DATE = "hire_date", "입사일 기준"
        FISCAL_YEAR = "fiscal_year", "회계연도 기준"

    workspace = models.OneToOneField(
        "workspace.Workspace",
        on_delete=models.CASCADE,
        related_name="leave_policy",
        help_text="워크스페이스",
    )
    basis = models.CharField(
        max_length=20,
        choices=Basis.choices,
        default=Basis.HIRE_DATE,
        help_text="연차 부여 기준",
    )
    updated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
        help_text="마지막 변경자",
    )

    def __str__(self) -> str:
        return f"{self.workspace_id}:{self.basis}"


class LeaveGrant(CommonModel):
    """대표(소유자·관리자)가 법정 연차와 별도로 더 준 휴가입니다."""

    workspace = models.ForeignKey(
        "workspace.Workspace",
        on_delete=models.CASCADE,
        related_name="leave_grants",
        help_text="워크스페이스",
    )
    employee = models.ForeignKey(
        "workspace.Record",
        on_delete=models.CASCADE,
        related_name="leave_grants",
        help_text="임직원 레코드",
    )
    days = models.DecimalField(max_digits=4, decimal_places=1, help_text="부여 일수")
    reason = models.CharField(max_length=200, blank=True, default="", help_text="부여 사유")
    granted_on = models.DateField(help_text="부여일. 이 날짜가 속한 연차 기간에 더합니다.")
    granted_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
        help_text="부여자",
    )

    class Meta(CommonModel.Meta):
        ordering = ["-granted_on", "-id"]

    def __str__(self) -> str:
        return f"{self.employee_id}:{self.days}"
