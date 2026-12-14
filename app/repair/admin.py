from django.contrib import admin

from repair.models import RepairStatement, RepairStockMovement


class ReadOnlyAdmin(admin.ModelAdmin):
    """재고와 맞물린 기록이라 화면에서 고치거나 지우지 않습니다. 취소는 API로 합니다."""

    def has_add_permission(self, request) -> bool:
        return False

    def has_change_permission(self, request, obj=None) -> bool:
        return False

    def has_delete_permission(self, request, obj=None) -> bool:
        return False


@admin.register(RepairStatement)
class RepairStatementAdmin(ReadOnlyAdmin):
    list_display = ["document_no", "workspace", "status", "issued_by", "created_at"]
    list_filter = ["status", "workspace"]
    search_fields = ["document_no"]


@admin.register(RepairStockMovement)
class RepairStockMovementAdmin(ReadOnlyAdmin):
    list_display = ["statement", "item_title", "required", "deducted", "shortage"]
    search_fields = ["statement__document_no", "item_title"]
