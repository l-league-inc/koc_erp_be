from datetime import timedelta
from unittest.mock import patch

from channels.testing import WebsocketCommunicator
from django.contrib.auth import get_user_model
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.test import TestCase, TransactionTestCase
from django.utils import timezone
from ninja.testing import TestAsyncClient

from notice.api import router
from notice.models import Notice, NoticeRead
from notification.consumers import NotificationConsumer
from notification.models import Notification
from user.api import router as user_router
from workspace.models import Workspace, WorkspaceMember
from workspace.seed import WORKSPACE_SLUG

User = get_user_model()
PASSWORD = "password1234!"


class NoticeCase(TestCase):
    def setUp(self) -> None:
        self.client = TestAsyncClient(router)
        self.auth_client = TestAsyncClient(user_router)
        self.system_admin = User.objects.create_superuser(
            email="admin@example.com",
            password=PASSWORD,
            phone_number="01099999999",
            status=User.UserStatusChoice.ACTIVE,
        )
        self.owner = self._user("owner@example.com", "01000000001")
        self.manager = self._user("manager@example.com", "01000000002")
        self.member = self._user("member@example.com", "01000000003")
        self.outsider = self._user("outsider@example.com", "01000000004")

        koc = Workspace.objects.create(name="KOC", slug=WORKSPACE_SLUG)
        other = Workspace.objects.create(name="개인", slug="private")
        Role = WorkspaceMember.Role
        for workspace, user, role in (
            (koc, self.owner, Role.OWNER),
            (koc, self.manager, Role.ADMIN),
            (koc, self.member, Role.MEMBER),
            (other, self.outsider, Role.OWNER),
        ):
            WorkspaceMember.objects.create(workspace=workspace, user=user, role=role)

    def _user(self, email: str, phone: str):
        return User.objects.create_user(
            email=email,
            password=PASSWORD,
            phone_number=phone,
            status=User.UserStatusChoice.ACTIVE,
        )

    def _notice(self, title: str, days_ago: int = 0, **values) -> Notice:
        notice = Notice.objects.create(title=title, content="내용", **values)
        created_at = timezone.now() - timedelta(days=days_ago)
        Notice.objects.filter(id=notice.id).update(
            created_at=created_at, published_at=created_at
        )
        return notice

    async def login(self, user) -> dict[str, str]:
        response = await self.auth_client.post(
            "/login", json={"email": user.email, "password": PASSWORD}
        )
        return {"Authorization": f"Bearer {response.json()['access']}"}


class TestNoticePermission(NoticeCase):
    async def test_only_company_managers_can_write(self) -> None:
        payload = {"title": "공지", "content": "내용", "hidden": True}
        for user, expected in (
            (self.system_admin, 201),
            (self.owner, 201),
            (self.manager, 201),
            (self.member, 403),
            (self.outsider, 403),
        ):
            with self.subTest(user=user.email):
                headers = await self.login(user)
                response = await self.client.post("/admin", json=payload, headers=headers)
                self.assertEqual(response.status_code, expected)

    async def test_member_is_denied_on_every_admin_route(self) -> None:
        notice = await Notice.objects.acreate(title="비공개", content="내용", hidden=True)
        headers = await self.login(self.member)
        for method, path in (
            ("get", "/admin"),
            ("get", f"/admin/{notice.id}"),
            ("patch", f"/admin/{notice.id}"),
            ("delete", f"/admin/{notice.id}"),
        ):
            with self.subTest(method=method, path=path):
                kwargs = {"json": {"hidden": False}} if method == "patch" else {}
                response = await getattr(self.client, method)(path, headers=headers, **kwargs)
                self.assertEqual(response.status_code, 403)
        await notice.arefresh_from_db()
        self.assertTrue(notice.hidden)

    async def test_login_is_required(self) -> None:
        notice = await Notice.objects.acreate(title="공개", content="내용")
        for path in ("", "/unread-count", f"/{notice.id}"):
            with self.subTest(path=path):
                self.assertEqual((await self.client.get(path)).status_code, 401)
        self.assertEqual((await self.client.post(f"/{notice.id}/read")).status_code, 401)


class TestNoticeHidden(NoticeCase):
    async def test_employee_never_gets_hidden_notice(self) -> None:
        hidden = await Notice.objects.acreate(title="비공개", content="내용", hidden=True)
        public = await Notice.objects.acreate(title="공개", content="내용")
        # 관리자여도 직원용 API에서는 비공개 공지를 받지 않습니다.
        for user in (self.member, self.owner):
            headers = await self.login(user)
            for query in ("", "?hidden=true", "?hidden=true&page_size=all", "?hidden=false"):
                with self.subTest(user=user.email, query=query):
                    response = await self.client.get(query, headers=headers)
                    self.assertEqual([row["id"] for row in response.json()["data"]], [public.id])
            self.assertEqual((await self.client.get(f"/{hidden.id}", headers=headers)).status_code, 404)
            response = await self.client.post(f"/{hidden.id}/read", headers=headers)
            self.assertEqual(response.status_code, 404)
        self.assertEqual(await NoticeRead.objects.acount(), 0)

    async def test_admin_counts_drafts(self) -> None:
        await Notice.objects.acreate(title="비공개", content="내용", hidden=True)
        await Notice.objects.acreate(title="공개", content="내용")
        headers = await self.login(self.owner)
        response = await self.client.get("/admin?hidden=true&page_size=1", headers=headers)
        self.assertEqual(response.json()["totalCnt"], 1)


class TestNoticeRead(NoticeCase):
    async def test_read_is_per_user_and_idempotent(self) -> None:
        notice = await Notice.objects.acreate(title="공지", content="내용")
        await Notice.objects.acreate(title="다른 공지", content="내용")
        headers = await self.login(self.member)

        detail = (await self.client.get(f"/{notice.id}", headers=headers)).json()
        self.assertFalse(detail["is_read"])
        self.assertEqual((detail["read_count"], detail["target_count"]), (0, 5))

        for _ in range(2):
            response = await self.client.post(f"/{notice.id}/read", headers=headers)
            self.assertEqual(response.status_code, 200)
            self.assertEqual(
                response.json(),
                {"notice_id": notice.id, "is_read": True, "unread_count": 1},
            )
        self.assertEqual(await NoticeRead.objects.acount(), 1)

        detail = (await self.client.get(f"/{notice.id}", headers=headers)).json()
        self.assertTrue(detail["is_read"])
        self.assertEqual(detail["read_count"], 1)

        other = await self.login(self.owner)
        row = (await self.client.get(f"/{notice.id}", headers=other)).json()
        self.assertFalse(row["is_read"])
        self.assertEqual(row["read_count"], 1)

    async def test_unread_count_and_filter(self) -> None:
        read = await Notice.objects.acreate(title="읽은 공지", content="내용")
        unread = await Notice.objects.acreate(title="안 읽은 공지", content="내용")
        await Notice.objects.acreate(title="비공개", content="내용", hidden=True)
        deleted = await Notice.objects.acreate(title="삭제", content="내용")
        await deleted.adelete()
        await NoticeRead.objects.acreate(notice=read, user=self.member)
        await NoticeRead.objects.acreate(notice=unread, user=self.owner)

        headers = await self.login(self.member)
        response = await self.client.get("/unread-count", headers=headers)
        self.assertEqual(response.json(), {"unread_count": 1})
        for value, expected in (("false", unread.id), ("true", read.id)):
            response = await self.client.get(f"?is_read={value}", headers=headers)
            self.assertEqual([row["id"] for row in response.json()["data"]], [expected])

    async def test_suspended_reader_leaves_both_counts(self) -> None:
        notice = await Notice.objects.acreate(title="공지", content="내용")
        for user in (self.member, self.manager):
            await NoticeRead.objects.acreate(notice=notice, user=user)
        self.manager.status = User.UserStatusChoice.SUSPENDED
        await self.manager.asave()
        headers = await self.login(self.member)
        row = (await self.client.get("", headers=headers)).json()["data"][0]
        self.assertEqual((row["read_count"], row["target_count"]), (1, 4))


class TestNoticePin(NoticeCase):
    def setUp(self) -> None:
        super().setUp()
        self._notice("고정 옛것", 9, is_pinned=True)
        self._notice("고정 새것", 5, is_pinned=True)
        self._notice("일반 옛것", 3)
        self._notice("일반 새것", 1)

    async def test_pinned_first_then_latest(self) -> None:
        headers = await self.login(self.owner)
        expected = ["고정 새것", "고정 옛것", "일반 새것", "일반 옛것"]
        for path in ("", "/admin"):
            with self.subTest(path=path):
                response = await self.client.get(path, headers=headers)
                self.assertEqual([row["title"] for row in response.json()["data"]], expected)

    async def test_pin_can_be_changed(self) -> None:
        headers = await self.login(self.owner)
        notice = await Notice.objects.aget(title="일반 옛것")
        response = await self.client.patch(
            f"/admin/{notice.id}", json={"is_pinned": True}, headers=headers
        )
        self.assertTrue(response.json()["is_pinned"])
        rows = (await self.client.get("", headers=headers)).json()["data"]
        self.assertEqual(rows[0]["title"], "일반 옛것")


class TestNoticePublishedAt(NoticeCase):
    async def test_old_draft_goes_to_top_when_published(self) -> None:
        draft = await Notice.objects.acreate(title="초안", content="내용", hidden=True)
        long_ago = timezone.now() - timedelta(days=7)
        await Notice.objects.filter(id=draft.id).aupdate(created_at=long_ago)
        yesterday = timezone.now() - timedelta(days=1)
        public = await Notice.objects.acreate(title="어제 공지", content="내용")
        await Notice.objects.filter(id=public.id).aupdate(
            created_at=yesterday, published_at=yesterday
        )
        headers = await self.login(self.owner)

        rows = (await self.client.get("/admin", headers=headers)).json()["data"]
        self.assertEqual([row["id"] for row in rows], [public.id, draft.id])
        self.assertIsNone(rows[1]["published_at"])

        path = f"/admin/{draft.id}"
        first = (await self.client.patch(path, json={"hidden": False}, headers=headers)).json()
        self.assertIsNotNone(first["published_at"])
        rows = (await self.client.get("", headers=headers)).json()["data"]
        self.assertEqual([row["id"] for row in rows], [draft.id, public.id])

        for hidden in (True, False):
            again = await self.client.patch(path, json={"hidden": hidden}, headers=headers)
            self.assertEqual(again.json()["published_at"], first["published_at"])

    async def test_client_cannot_set_published_at(self) -> None:
        headers = await self.login(self.owner)
        payload = {"title": "공지", "content": "내용", "published_at": "2000-01-01T00:00:00"}
        created = (await self.client.post("/admin", json=payload, headers=headers)).json()
        self.assertFalse(created["published_at"].startswith("2000"))

    def test_admin_show_action_fills_only_empty_dates(self) -> None:
        draft = Notice.objects.create(title="초안", content="내용", hidden=True)
        hidden = self._notice("숨긴 공지", 3)
        Notice.objects.filter(id=hidden.id).update(hidden=True)
        hidden.refresh_from_db()
        browser = self.client_class()
        browser.force_login(self.system_admin)
        data = {"action": "show_notices", "_selected_action": [draft.id, hidden.id]}
        # 비공개만 걸러 본 화면에서 실행해도 채워져야 합니다.
        browser.post("/admin/notice/notice/?hidden__exact=1", data)
        draft.refresh_from_db()
        before = hidden.published_at
        hidden.refresh_from_db()
        self.assertFalse(draft.hidden or hidden.hidden)
        self.assertIsNotNone(draft.published_at)
        self.assertEqual(hidden.published_at, before)


class TestNoticeMigration(TransactionTestCase):
    def test_existing_public_notices_get_created_at(self) -> None:
        executor = MigrationExecutor(connection)
        latest = executor.loader.graph.leaf_nodes()
        executor.migrate([("notice", "0002_initial")])
        try:
            old = executor.loader.project_state([("notice", "0002_initial")]).apps
            OldNotice = old.get_model("notice", "Notice")
            public = OldNotice.objects.create(title="공개", content="내용")
            hidden = OldNotice.objects.create(title="비공개", content="내용", hidden=True)
        finally:
            executor = MigrationExecutor(connection)
            executor.migrate(latest)
        self.assertEqual(Notice.objects.get(id=public.id).published_at, public.created_at)
        self.assertIsNone(Notice.objects.get(id=hidden.id).published_at)


class TestNoticeNotification(NoticeCase):
    async def _create(self, headers, **values):
        payload = {"title": "공지", "content": "내용", **values}
        response = await self.client.post("/admin", json=payload, headers=headers)
        self.assertEqual(response.status_code, 201)
        return response.json()

    async def test_publish_sends_metadata_to_everyone(self) -> None:
        headers = await self.login(self.owner)
        created = await self._create(headers, type="urgent")
        self.assertEqual(created["user"], self.owner.id)
        self.assertTrue(created["is_notification_sent"])
        rows = [row async for row in Notification.objects.all()]
        self.assertEqual(len(rows), 5)
        for row in rows:
            self.assertEqual(
                row.metadata,
                {"kind": "notice", "notice_id": created["id"], "notice_type": "urgent"},
            )

    async def test_draft_notifies_once_when_published(self) -> None:
        headers = await self.login(self.owner)
        path = f"/admin/{(await self._create(headers, hidden=True))['id']}"
        self.assertEqual(await Notification.objects.acount(), 0)
        for hidden in (False, True, False):
            await self.client.patch(path, json={"hidden": hidden}, headers=headers)
        self.assertEqual(await Notification.objects.acount(), 5)

    async def test_switch_off_sends_nothing_until_turned_on(self) -> None:
        headers = await self.login(self.owner)
        created = await self._create(headers, send_notification=False)
        path = f"/admin/{created['id']}"
        await self.client.patch(path, json={"title": "수정"}, headers=headers)
        self.assertEqual(await Notification.objects.acount(), 0)
        await self.client.patch(path, json={"send_notification": True}, headers=headers)
        self.assertEqual(await Notification.objects.acount(), 5)

    async def test_editing_public_notice_does_not_notify(self) -> None:
        notice = await Notice.objects.acreate(title="예전 공지", content="내용")
        headers = await self.login(self.owner)
        await self.client.patch(f"/admin/{notice.id}", json={"is_pinned": True}, headers=headers)
        self.assertEqual(await Notification.objects.acount(), 0)

    async def test_long_title_is_cut_to_message_length(self) -> None:
        headers = await self.login(self.owner)
        await self._create(headers, title="가" * 300)
        row = await Notification.objects.afirst()
        self.assertEqual(len(row.message), 200)

    async def test_require_confirm_defaults_to_urgent(self) -> None:
        headers = await self.login(self.owner)
        for values, expected in (
            ({"type": "notice"}, False),
            ({"type": "urgent"}, True),
            ({"type": "urgent", "require_confirm": False}, False),
            ({"type": "event", "require_confirm": True}, True),
        ):
            with self.subTest(values=values):
                created = await self._create(headers, hidden=True, **values)
                self.assertEqual(created["require_confirm"], expected)


class TestNoticeAdminPublishAction(NoticeCase):
    def test_publish_action_notifies_once(self) -> None:
        notice = Notice.objects.create(title="비공개", content="내용", hidden=True)
        browser = self.client_class()
        browser.force_login(self.system_admin)
        data = {
            "action": "publish_notices_and_send_notifications",
            "_selected_action": [notice.id],
        }
        for _ in range(2):
            response = browser.post("/admin/notice/notice/", data)
            self.assertEqual(response.status_code, 302)
        notice.refresh_from_db()
        self.assertFalse(notice.hidden)
        self.assertTrue(notice.is_notification_sent)
        self.assertEqual(Notification.objects.count(), 5)


class TestNoticeSocket(TransactionTestCase):
    """커밋 뒤에 보내는지 확인하려고 실제 트랜잭션을 씁니다."""

    def setUp(self) -> None:
        self.client = TestAsyncClient(router)
        self.admin = User.objects.create_superuser(
            email="admin@example.com",
            password=PASSWORD,
            phone_number="01099999999",
            status=User.UserStatusChoice.ACTIVE,
        )
        self.member = User.objects.create_user(
            email="member@example.com",
            password=PASSWORD,
            phone_number="01000000003",
            status=User.UserStatusChoice.ACTIVE,
        )

    async def _headers(self) -> dict[str, str]:
        response = await TestAsyncClient(user_router).post(
            "/login", json={"email": self.admin.email, "password": PASSWORD}
        )
        return {"Authorization": f"Bearer {response.json()['access']}"}

    async def _connect(self) -> WebsocketCommunicator:
        socket = WebsocketCommunicator(
            NotificationConsumer.as_asgi(), f"/ws/notification/{self.member.id}/"
        )
        socket.scope["user"] = self.member
        socket.scope["url_route"] = {"kwargs": {"user_id": self.member.id}}
        connected, _ = await socket.connect()
        self.assertTrue(connected)
        self.assertEqual((await socket.receive_json_from())["type"], "user_connected")
        return socket

    async def test_connected_member_gets_notice_when_published(self) -> None:
        headers = await self._headers()
        socket = await self._connect()
        payload = {"title": "점검", "content": "내용", "type": "urgent", "hidden": True}
        draft = (await self.client.post("/admin", json=payload, headers=headers)).json()
        self.assertTrue(await socket.receive_nothing())

        await self.client.patch(
            f"/admin/{draft['id']}", json={"hidden": False}, headers=headers
        )
        event = await socket.receive_json_from()
        saved = await Notification.objects.aget(user=self.member)
        self.assertEqual(event["type"], "new_notification")
        self.assertTrue(event["has_unread"])
        self.assertEqual(event["notification"]["id"], saved.id)
        self.assertEqual(event["notification"]["message"], "[긴급공지] 점검")
        self.assertEqual(
            event["notification"]["metadata"],
            {"kind": "notice", "notice_id": draft["id"], "notice_type": "urgent"},
        )
        self.assertTrue(await socket.receive_nothing())
        await socket.disconnect()

    async def test_socket_failure_does_not_block_publishing(self) -> None:
        headers = await self._headers()
        with (
            patch("notification.realtime.get_channel_layer", side_effect=OSError("redis")),
            self.assertLogs("django", level="ERROR"),
        ):
            response = await self.client.post(
                "/admin", json={"title": "공지", "content": "내용"}, headers=headers
            )
        self.assertEqual(response.status_code, 201)
        self.assertEqual(await Notification.objects.acount(), 2)
