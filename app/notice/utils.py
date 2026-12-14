from typing import Any

from django.contrib.auth import get_user_model
from django.db import transaction
from django.db.models import Count, Exists, F, OuterRef, QuerySet, Subquery, Value
from django.db.models.functions import Coalesce
from ninja.errors import HttpError

from notice.models import Notice, NoticeRead
from notification.models import Notification
from notification.realtime import publish_notifications

User = get_user_model()

NOTIFICATION_KIND = "notice"
NOT_FOUND_MESSAGE = "해당 공지사항을 찾을 수 없습니다."


def notice_recipients() -> QuerySet:
    """공지 알림을 받고 읽음 집계에 들어가는 사용자입니다."""
    return User.objects.exclude(
        login_method=User.LoginMethodChoices.TOSS,
    ).filter(
        status=User.UserStatusChoice.ACTIVE,
    )


def _unread_notices(user) -> QuerySet[Notice]:
    return Notice.objects.filter(hidden=False).exclude(
        id__in=NoticeRead.objects.filter(user=user).values("notice_id")
    )


def _with_read_state(queryset: QuerySet[Notice], user) -> QuerySet[Notice]:
    """본인 읽음 여부와 읽음 집계를 붙이고, 고정 공지 먼저 최신순으로 정렬합니다.

    최신순은 게시일 기준이고, 아직 게시하지 않은 공지는 작성일을 씁니다.
    """
    read_counts = (
        NoticeRead.objects.filter(notice=OuterRef("pk"), user__in=notice_recipients())
        .order_by()
        .values("notice")
        .annotate(total=Count("pk"))
        .values("total")
    )
    return queryset.annotate(
        is_read=Exists(NoticeRead.objects.filter(notice=OuterRef("pk"), user=user)),
        read_count=Coalesce(Subquery(read_counts), 0),
        target_count=Value(notice_recipients().count()),
    ).order_by("-is_pinned", Coalesce("published_at", "created_at").desc(), "-id")


def list_notices(user) -> QuerySet[Notice]:
    """직원용 목록입니다. 비공개 공지는 어떤 조건으로도 나오지 않습니다."""
    return _with_read_state(Notice.objects.filter(hidden=False), user)


def list_admin_notices(user) -> QuerySet[Notice]:
    return _with_read_state(Notice.objects.all(), user)


def get_admin_notice(user, notice_id: int) -> Notice:
    notice = list_admin_notices(user).filter(id=notice_id).first()
    if notice is None:
        raise HttpError(404, NOT_FOUND_MESSAGE)
    return notice


def view_notice(user, notice_id: int) -> Notice:
    """직원용 상세를 돌려주고 조회수를 1 올립니다. 읽음 처리는 하지 않습니다."""
    notice = list_notices(user).filter(id=notice_id).first()
    if notice is None:
        raise HttpError(404, NOT_FOUND_MESSAGE)
    Notice.objects.filter(id=notice_id).update(view_count=F("view_count") + 1)
    return notice


def count_unread(user) -> int:
    return _unread_notices(user).count()


def mark_read(user, notice_id: int) -> dict[str, Any]:
    """공지를 읽음 처리합니다. 여러 번 불러도 기록은 하나입니다."""
    notice = Notice.objects.filter(id=notice_id, hidden=False).first()
    if notice is None:
        raise HttpError(404, NOT_FOUND_MESSAGE)
    NoticeRead.objects.get_or_create(notice=notice, user=user)
    return {"notice_id": notice.id, "is_read": True, "unread_count": count_unread(user)}


@transaction.atomic
def create_notice(user, data: dict[str, Any]) -> Notice:
    values = dict(data)
    if values.get("require_confirm") is None:
        values["require_confirm"] = values.get("type") == Notice.TypeChoices.urgent
    notice = Notice.objects.create(user=user, **values)
    if _should_notify(notice):
        send_notice_notifications(notice)
    return get_admin_notice(user, notice.id)


@transaction.atomic
def update_notice(user, notice_id: int, data: dict[str, Any]) -> Notice:
    notice = get_admin_notice(user, notice_id)
    notified_before = _should_notify(notice)
    for key, value in data.items():
        setattr(notice, key, value)
    # 바꾼 칸만 저장해 동시에 오른 조회수나 알림 전송 여부를 되돌리지 않습니다.
    notice.save(update_fields=[*data, "updated_at"])
    if _should_notify(notice) and not notified_before:
        send_notice_notifications(notice)
    return get_admin_notice(user, notice_id)


def delete_notice(user, notice_id: int) -> None:
    get_admin_notice(user, notice_id).delete()


def _should_notify(notice: Notice) -> bool:
    return not notice.hidden and notice.send_notification


@transaction.atomic
def send_notice_notifications(notice: Notice) -> bool:
    """공개 공지를 전 직원에게 한 번만 알립니다. 이미 보냈거나 비공개면 False입니다."""
    claimed = Notice.objects.filter(
        id=notice.id, hidden=False, is_notification_sent=False
    ).update(is_notification_sent=True)
    if not claimed:
        return False
    notice.is_notification_sent = True

    max_length = Notification._meta.get_field("message").max_length
    message = f"[{notice.get_type_display()}] {notice.title}"[:max_length]
    created = Notification.objects.bulk_create(
        Notification(
            user=user,
            message=message,
            metadata={
                "kind": NOTIFICATION_KIND,
                "notice_id": notice.id,
                "notice_type": notice.type,
            },
        )
        for user in notice_recipients()
    )
    # 저장이 확정된 뒤에 보내야 받은 화면이 바로 조회해도 공지가 있습니다.
    transaction.on_commit(lambda: publish_notifications(created))
    return True
