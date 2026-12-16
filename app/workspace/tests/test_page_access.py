from asgiref.sync import sync_to_async
from channels.testing import WebsocketCommunicator
from django.test import TransactionTestCase

from attendance import service as attendance
from dashboard import service as dashboard
from workspace.consumers import CollabConsumer
from workspace.models import (
    Database,
    Page,
    PageFavorite,
    RecordActivity,
    Workspace,
    WorkspaceMember,
)
from workspace.page_access import save_page_access
from workspace.tests.test_members import MemberFixture
from workspace.tree import ensure_database_page
from workspace.utils import create_record

Role = WorkspaceMember.Role


class PageAccessTests(MemberFixture):
    def setUp(self):
        super().setUp()
        self.employees = self._database("employees", "hr")
        self.leave = self._database("leave", "hr")
        self.hr_seed = self._database("hr")
        self.clients = self._database("clients", "gov")
        self.inventory = self._database("inventory")
        self.record = self._record(self.clients, "거래처 비밀")
        self.open_record = self._record(self.leave, "휴가 공개")
        self.folder = Page.objects.get(workspace=self.workspace, slug="gov")
        self.document = Page.objects.create(
            workspace=self.workspace, parent=self.folder, kind=Page.Kind.DOCUMENT, name="거래처 문서"
        )

    def _database(self, slug: str, section: str = "") -> Database:
        database = Database.objects.create(
            workspace=self.workspace, name=slug, slug=slug, section=section, section_slug=section
        )
        database.properties.create(name="이름", slug="title", type="title")
        database.page = ensure_database_page(database)
        return database

    def _record(self, database: Database, title: str) -> int:
        return create_record(
            self.owner, database.id, {"title": title, "values": {}}, RecordActivity.Source.USER
        )["id"]

    def _hide(self, *keys: str, user=None) -> None:
        WorkspaceMember.objects.filter(workspace=self.workspace, user=user or self.member).update(
            hidden_pages=list(keys)
        )

    async def _get(self, path: str, user=None):
        return await self.client.get(path, headers=self.headers(user or self.member))

    async def _save(self, members: list, user=None):
        return await self.client.put(
            f"/{self.workspace.id}/page-access",
            json={"members": members},
            headers=self.headers(user or self.admin),
        )

    async def _database_slugs(self, user=None) -> set[str]:
        return {item["slug"] for item in (await self._get("/database", user)).json()}

    # ── 저장·조회 API ──

    async def test_manager_saves_and_member_reads_own(self):
        keys = ["section:gov", f"database:{self.leave.id}"]
        saved = await self._save([{"user_id": self.member.id, "hidden": [*keys, "section:gov"]}])
        self.assertEqual(saved.status_code, 200, saved.content)
        by_id = {item["user_id"]: item for item in saved.json()}
        self.assertEqual(by_id[self.member.id]["hidden"], sorted(keys))
        self.assertTrue(by_id[self.owner.id]["full_access"])
        listed = await self._get(f"/{self.workspace.id}/page-access", self.admin)
        self.assertEqual(listed.json(), saved.json())
        mine = await self._get(f"/{self.workspace.id}/page-access/me")
        self.assertEqual(mine.json()["hidden"], sorted(keys))
        cleared = await self._save([{"user_id": self.member.id, "hidden": []}])
        self.assertEqual({tuple(item["hidden"]) for item in cleared.json()}, {()})

    async def test_member_cannot_manage(self):
        self.assertEqual((await self._get(f"/{self.workspace.id}/page-access")).status_code, 403)
        denied = await self._save([{"user_id": self.member.id, "hidden": []}], self.member)
        self.assertEqual(denied.status_code, 403)

    async def test_bad_input_saves_nothing(self):
        other = await Workspace.objects.acreate(name="다른", slug="other")
        foreign = await Database.objects.acreate(workspace=other, name="x", slug="x")
        good = {"user_id": self.member.id, "hidden": ["section:gov"]}
        cases = [
            ([{"user_id": self.member.id, "hidden": ["page:1"]}], 400),
            ([{"user_id": self.member.id, "hidden": ["section:Bad Key"]}], 400),
            ([{"user_id": self.member.id, "hidden": [f"database:{foreign.id}"]}], 400),
            ([good, {"user_id": self.newcomer.id, "hidden": []}], 404),
            ([good, {"user_id": self.owner.id, "hidden": ["section:hr"]}], 400),
            ([good, good], 400),
        ]
        for members, status in cases:
            response = await self._save(members)
            self.assertEqual(response.status_code, status, (members, response.content))
        self.assertIn("clients", await self._database_slugs())

    async def test_deleted_database_key_is_dropped(self):
        key = f"database:{self.leave.id}"
        await self._save([{"user_id": self.member.id, "hidden": [key]}])
        await sync_to_async(self.leave.delete)()
        listed = await self._get(f"/{self.workspace.id}/page-access/me")
        self.assertEqual(listed.json()["hidden"], [])
        saved = await self._save([{"user_id": self.member.id, "hidden": [key]}])
        self.assertEqual(saved.status_code, 200, saved.content)

    # ── 차단 ──

    async def test_section_hides_databases_and_keeps_standalone(self):
        await sync_to_async(self._hide)("section:hr", "section:purchase")
        self.assertEqual(await self._database_slugs(), {"employees", "clients"})
        await sync_to_async(self._hide)(f"database:{self.employees.id}")
        self.assertEqual(await self._database_slugs(), {"leave", "hr", "clients", "inventory"})

    async def test_hidden_section_blocks_every_read(self):
        comment = await self.client.post(
            f"/record/{self.record}/comment", json={"body": "댓글"}, headers=self.headers(self.owner)
        )
        self.assertEqual(comment.status_code, 201, comment.content)
        await PageFavorite.objects.acreate(user=self.member, page=self.document)
        await sync_to_async(self._hide)("section:gov")
        page_id = self.clients.page.id
        paths = [
            f"/database/{self.clients.id}",
            f"/database/{self.clients.id}/property",
            f"/database/{self.clients.id}/view",
            f"/database/{self.clients.id}/template",
            f"/record/{self.record}",
            f"/record/{self.record}/block",
            f"/record/{self.record}/activity",
            f"/record/{self.record}/comment",
            f"/record/{self.record}/revision",
            f"/page/{page_id}",
            f"/page/{self.folder.id}",
            f"/page/{self.document.id}",
            f"/page/{self.document.id}/block",
        ]
        for path in paths:
            self.assertEqual((await self._get(path)).status_code, 403, path)
            self.assertEqual((await self._get(path, self.admin)).status_code, 200, path)

        pages = (await self._get(f"/{self.workspace.id}/page")).json()
        self.assertFalse({self.folder.id, page_id, self.document.id} & {item["id"] for item in pages})
        self.assertEqual((await self._get(f"/{self.workspace.id}/favorite")).json(), [])
        for body in ({"database_id": self.clients.id}, {"database_slug": "clients"}):
            blocked = await self.client.post("/query", json=body, headers=self.headers(self.member))
            self.assertEqual(blocked.status_code, 403, body)
        everything = await self.client.post(
            "/query", json={"workspace_id": self.workspace.id}, headers=self.headers(self.member)
        )
        self.assertEqual([item["id"] for item in everything.json()["data"]], [self.open_record])
        found = await self.client.post(
            "/search",
            json={"workspace_id": self.workspace.id, "q": "거래처"},
            headers=self.headers(self.member),
        )
        self.assertEqual(found.json()["count"], 0)
        activity = await sync_to_async(dashboard.activity)(self.member, self.workspace.id)
        self.assertEqual({item["record_id"] for item in activity}, {self.open_record})

    async def test_hidden_record_cannot_be_written_or_restored(self):
        await sync_to_async(self._hide)("section:gov")
        headers = self.headers(self.member)
        edited = await self.client.patch(f"/record/{self.record}", json={"title": "x"}, headers=headers)
        self.assertEqual(edited.status_code, 403)
        await self.client.delete(f"/record/{self.record}", headers=self.headers(self.owner))
        await self.client.delete(f"/page/{self.document.id}", headers=self.headers(self.owner))
        trash = (await self._get(f"/{self.workspace.id}/trash")).json()
        self.assertEqual(trash, [])
        for path in (f"/record/{self.record}/restore", f"/page/{self.document.id}/restore"):
            self.assertEqual((await self.client.post(path, headers=headers)).status_code, 403, path)

    async def test_linked_view_of_hidden_database_is_hidden(self):
        linked = await Page.objects.acreate(
            workspace=self.workspace, kind=Page.Kind.LINKED_VIEW, name="보기", database=self.clients
        )
        await sync_to_async(self._hide)(f"database:{self.clients.id}")
        self.assertEqual((await self._get(f"/page/{linked.id}")).status_code, 403)
        self.assertEqual((await self._get(f"/page/{self.document.id}")).status_code, 200)

    async def test_manager_ignores_stored_keys(self):
        await sync_to_async(self._hide)("section:gov", user=self.admin)
        self.assertIn("clients", await self._database_slugs(self.admin))
        mine = await self._get(f"/{self.workspace.id}/page-access/me", self.admin)
        self.assertEqual((mine.json()["full_access"], mine.json()["hidden"]), (True, []))


class DedicatedFeatureTests(MemberFixture):
    """페이지를 숨겨도 출근 버튼처럼 본인만 다루는 기능은 그대로 됩니다."""

    async def test_clock_in_works_while_attendance_page_is_hidden(self):
        await sync_to_async(self._prepare)()
        status = await sync_to_async(attendance.clock_in)(self.member, self.workspace.id)
        self.assertEqual(status["state"], "in")
        again = await sync_to_async(attendance.today_status)(self.member, self.workspace.id)
        self.assertEqual(again["record_id"], status["record_id"])
        blocked = await self.client.get(
            f"/record/{status['record_id']}", headers=self.headers(self.member)
        )
        self.assertEqual(blocked.status_code, 403)

    def _prepare(self) -> None:
        from workspace.models import Property

        employees = Database.objects.create(workspace=self.workspace, name="임직원", slug="employees")
        employees.properties.create(name="이름", slug="title", type="title")
        employees.properties.create(name="이메일", slug="email", type="email")
        rows = Database.objects.create(workspace=self.workspace, name="근무 기록", slug="attendance")
        rows.properties.create(name="제목", slug="title", type="title")
        rows.properties.create(
            name="임직원", slug="employee", type="relation", config={"database_id": employees.id}
        )
        for slug in ("work_date", "check_in", "check_out"):
            Property.objects.create(database=rows, name=slug, slug=slug, type="date")
        create_record(
            self.owner,
            employees.id,
            {"title": "member", "values": {"email": self.member.email}},
            RecordActivity.Source.USER,
        )
        save_page_access(
            self.owner,
            self.workspace.id,
            [
                {
                    "user_id": self.member.id,
                    "hidden": [f"database:{employees.id}", f"database:{rows.id}"],
                }
            ],
        )


class OpenDocumentSocketTests(TransactionTestCase):
    _user = MemberFixture._user

    def setUp(self):
        self.workspace = Workspace.objects.create(name="KOC", slug="koc")
        self.owner = self._user("owner@example.com", Role.OWNER)
        self.member = self._user("member@example.com", Role.MEMBER)
        self.folder = Page.objects.create(
            workspace=self.workspace, kind=Page.Kind.FOLDER, name="정부과제", slug="gov"
        )
        self.document = Page.objects.create(
            workspace=self.workspace, parent=self.folder, kind=Page.Kind.DOCUMENT, name="문서"
        )

    def _socket(self) -> WebsocketCommunicator:
        socket = WebsocketCommunicator(CollabConsumer.as_asgi(), "/ws/")
        socket.scope["user"] = self.member
        socket.scope["url_route"] = {
            "kwargs": {
                "workspace_id": self.workspace.id,
                "target": "page",
                "target_id": self.document.id,
            }
        }
        return socket

    async def test_open_document_closes_when_hidden(self):
        socket = self._socket()
        connected, _ = await socket.connect()
        self.assertTrue(connected)
        for _ in range(2):
            await socket.receive_json_from()
        await sync_to_async(save_page_access)(
            self.owner, self.workspace.id, [{"user_id": self.member.id, "hidden": ["section:gov"]}]
        )
        closed = await socket.receive_output(timeout=3)
        self.assertEqual(closed["type"], "websocket.close")
        refused, _ = await self._socket().connect()
        self.assertFalse(refused)
