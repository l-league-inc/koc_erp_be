from ninja import Field, FilterSchema, ModelSchema
from notice.models import Notice
from typing import Optional

from api.choices import enum_field


class NoticeCreateSchema(ModelSchema):
    require_confirm: Optional[bool] = Field(
        None, description="'확인했어요'를 받을지 여부. 비우면 긴급공지만 true입니다."
    )

    class Meta:
        model = Notice
        exclude = (
            "id",
            "user",
            "view_count",
            "is_notification_sent",
            "published_at",
            "created_at",
            "updated_at",
            "deleted_at",
        )


class NoticeUpdateSchema(ModelSchema):
    title: Optional[str] = Field(None, description="Title")
    content: Optional[str] = Field(None, description="Content")

    class Meta:
        model = Notice
        exclude = (
            "id",
            "user",
            "view_count",
            "is_notification_sent",
            "published_at",
            "created_at",
            "updated_at",
            "deleted_at",
        )


class NoticeFilterSchema(FilterSchema):
    """직원용 필터입니다. 비공개 여부는 조건으로 받지 않습니다."""

    type: Optional[str] = enum_field(
        "공지 타입", Notice.TypeChoices, default=None, q="type"
    )
    render: Optional[str] = enum_field(
        "렌더링 방식", Notice.RenderChoices, default=None, q="render"
    )
    is_read: Optional[bool] = Field(
        None, q="is_read", description="읽음 여부. false면 안 읽은 공지만"
    )


class NoticeAdminFilterSchema(NoticeFilterSchema):
    hidden: Optional[bool] = Field(
        None, q="hidden", description="비공개 여부. true면 임시 저장·비공개만"
    )
