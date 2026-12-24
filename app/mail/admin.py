from django import forms
from django.contrib import admin, messages
from ninja.errors import HttpError

from mail import crypto, representative
from mail.models import RepresentativeMailAccount, RepresentativeMailLog, UserMailAccount
from mail.service import verify_stored_account


def _verify_selected(modeladmin, request, queryset, verify) -> None:
    ok = 0
    failed: list[str] = []
    for account in queryset:
        try:
            verify(account)
        except HttpError as exc:
            failed.append(f"{account.username}: {exc.message}")
            continue
        ok += 1
    if ok:
        modeladmin.message_user(request, f"{ok}건 연결을 확인했습니다.", messages.SUCCESS)
    if failed:
        modeladmin.message_user(
            request,
            "연결에 실패했습니다. " + " ".join(failed),
            messages.ERROR,
        )


@admin.action(description="선택한 계정 연결 확인")
def verify_selected_accounts(modeladmin, request, queryset):
    _verify_selected(modeladmin, request, queryset, verify_stored_account)


@admin.action(description="선택한 대표 메일 연결 확인")
def verify_selected_representatives(modeladmin, request, queryset):
    _verify_selected(modeladmin, request, queryset, representative.verify_stored)


class UserMailAccountForm(forms.ModelForm):
    """앱 비밀번호는 평문으로 받지 않고 저장 직전에 암호화합니다."""

    app_password = forms.CharField(
        label="앱 비밀번호",
        required=False,
        widget=forms.PasswordInput(render_value=False, attrs={"autocomplete": "new-password"}),
        help_text="입력하면 AES로 암호화해 저장합니다. 수정할 때 비워 두면 기존 비밀번호를 유지합니다.",
    )

    class Meta:
        model = UserMailAccount
        fields = ("user", "provider", "username", "is_verified", "last_error")

    def clean_app_password(self) -> str:
        password = (self.cleaned_data.get("app_password") or "").strip()
        stored = (self.instance.password_encrypted or "").strip()
        if not stored and not password:
            raise forms.ValidationError("앱 비밀번호가 필요합니다.")
        return password

    def save(self, commit=True):
        account = super().save(commit=False)
        password = self.cleaned_data.get("app_password") or ""
        if password:
            account.password_encrypted = crypto.encrypt_secret(password)
        if commit:
            account.save()
            self.save_m2m()
        return account


@admin.register(UserMailAccount)
class UserMailAccountAdmin(admin.ModelAdmin):
    form = UserMailAccountForm
    list_display = (
        "id",
        "user",
        "provider",
        "username",
        "is_verified",
        "last_verified_at",
        "created_at",
    )
    list_filter = ("provider", "is_verified")
    search_fields = ("username", "user__email")
    actions = [verify_selected_accounts]
    fields = (
        "user",
        "provider",
        "username",
        "app_password",
        "password_encrypted",
        "is_verified",
        "last_verified_at",
        "last_error",
        "created_at",
        "updated_at",
        "deleted_at",
    )
    readonly_fields = (
        "password_encrypted",
        "last_verified_at",
        "last_error",
        "created_at",
        "updated_at",
        "deleted_at",
    )


class RepresentativeMailAccountForm(UserMailAccountForm):
    """대표 메일입니다. 저장한 뒤 목록에서 연결 확인을 실행합니다."""

    class Meta:
        model = RepresentativeMailAccount
        fields = (
            "workspace",
            "provider",
            "address",
            "sender_name",
            "username",
            "smtp_host",
            "smtp_port",
            "imap_host",
            "senders",
        )

    def clean(self):
        cleaned = super().clean()
        if cleaned.get("provider") == RepresentativeMailAccount.Provider.CUSTOM:
            for name in ("smtp_host", "imap_host"):
                if not cleaned.get(name):
                    self.add_error(name, "도메인 메일은 서버 주소가 필요합니다.")
        moved = set(representative.CONNECTION_FIELDS) & set(self.changed_data)
        if self.instance.pk and moved and not cleaned.get("app_password") and "app_password" not in self.errors:
            self.add_error("app_password", "메일 서버나 로그인 아이디를 바꾸면 앱 비밀번호를 다시 입력해야 합니다.")
        return cleaned


@admin.register(RepresentativeMailAccount)
class RepresentativeMailAccountAdmin(admin.ModelAdmin):
    form = RepresentativeMailAccountForm
    list_display = ("id", "workspace", "address", "provider", "is_verified", "last_verified_at", "last_error")
    list_filter = ("provider", "is_verified")
    search_fields = ("address", "username")
    autocomplete_fields = ("senders",)
    actions = [verify_selected_representatives]
    fields = (
        "workspace",
        "provider",
        "address",
        "sender_name",
        "username",
        "app_password",
        "smtp_host",
        "smtp_port",
        "imap_host",
        "senders",
        "is_verified",
        "last_verified_at",
        "last_error",
        "created_at",
        "updated_at",
    )
    readonly_fields = ("is_verified", "last_verified_at", "last_error", "created_at", "updated_at")


@admin.register(RepresentativeMailLog)
class RepresentativeMailLogAdmin(admin.ModelAdmin):
    """누가 대표 메일로 보냈는지 봅니다. 고치거나 지울 수 없습니다."""

    list_display = ("created_at", "user", "address", "to", "subject", "status")
    list_filter = ("status", "address")
    search_fields = ("subject", "user__email", "user__name")
    list_select_related = ("user",)

    def has_add_permission(self, request) -> bool:
        return False

    def has_change_permission(self, request, obj=None) -> bool:
        return False

    def has_delete_permission(self, request, obj=None) -> bool:
        return False
