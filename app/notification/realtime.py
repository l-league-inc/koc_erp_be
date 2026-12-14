"""저장한 알림을 접속 중인 사용자의 알림 소켓으로 보냅니다."""

import logging
from collections.abc import Sequence
from typing import Any

from asgiref.sync import async_to_sync
from channels.layers import get_channel_layer

from notification.models import Notification

logger = logging.getLogger("django")


def notification_event(notification: Notification) -> dict[str, Any]:
    """알림 목록 API의 항목과 같은 모양입니다."""
    created_at = notification.created_at
    return {
        "id": notification.id,
        "message": notification.message,
        "is_read": notification.is_read,
        "metadata": notification.metadata or {},
        "created_at": created_at.isoformat() if created_at is not None else None,
    }


def publish_notifications(notifications: Sequence[Notification]) -> None:
    """소켓으로 보냅니다. 실패해도 알림은 이미 저장돼 있으므로 기록만 남깁니다."""
    if not notifications:
        return
    try:
        async_to_sync(_send_all)(notifications)
    except Exception:
        logger.exception("notification push failed count=%s", len(notifications))


async def _send_all(notifications: Sequence[Notification]) -> None:
    channel_layer = get_channel_layer()
    if channel_layer is None:
        return
    for notification in notifications:
        await channel_layer.group_send(
            f"notification_{notification.user_id}",
            {
                "type": "new_notification",
                "notification": notification_event(notification),
                "has_unread": True,
            },
        )
