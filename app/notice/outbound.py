from ninja import Field, ModelSchema, Schema
from notice.models import Notice


class NoticeResponseSchema(ModelSchema):
    is_read: bool = Field(..., description="로그인한 사용자가 읽었는지 여부")
    read_count: int = Field(..., description="읽은 직원 수")
    target_count: int = Field(..., description="전체 직원 수")

    class Meta:
        model = Notice
        fields = "__all__"


class NoticeUnreadCountSchema(Schema):
    unread_count: int = Field(..., description="읽지 않은 공개 공지 수")


class NoticeReadResponseSchema(Schema):
    notice_id: int = Field(..., description="공지 id")
    is_read: bool = Field(..., description="항상 true")
    unread_count: int = Field(..., description="처리 후 남은 안 읽은 공지 수")
