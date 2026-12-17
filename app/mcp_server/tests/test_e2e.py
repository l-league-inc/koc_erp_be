"""실제 /mcp 입구로 도구 목록과 호출 권한을 확인합니다."""

import json
from typing import Any
from unittest.mock import patch

import httpx
from asgiref.sync import sync_to_async
from django.conf import settings
from django.contrib.auth import get_user_model
from django.test import TransactionTestCase, override_settings

from config.routing import get_application
from user.utils import get_access_token
from workspace.models import Database, Workspace
from workspace.pages import seed_koc_pages
from workspace.utils import create_record

User = get_user_model()


@override_settings(
    ALLOWED_HOSTS=["api.koc-erp.co.kr", "test"],
    MCP_RESOURCE_URL="https://api.koc-erp.co.kr/mcp",
)
class McpEndToEndTests(TransactionTestCase):
    def setUp(self):
        self.owner = self._user("ceo@example.com", "김대표")
        self.member = self._user("member@example.com", "이멤버")
        seed_koc_pages()
        self.workspace = Workspace.objects.get(slug="koc")
        employees = Database.objects.get(workspace=self.workspace, slug="employees")
        for user in (self.owner, self.member):
            create_record(
                self.owner,
                employees.id,
                {"title": user.name, "values": {"email": user.email, "employment_status": "재직"}},
                "user",
            )

    def _user(self, email: str, name: str):
        return User.objects.create_user(
            email=email,
            password="password1234!",
            status=User.UserStatusChoice.ACTIVE,
            name=name,
        )

    async def _rpc(self, user, method: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        token, _expires = get_access_token({"user_id": user.id, "env": settings.DJANGO_ENV_NAME})
        transport = httpx.ASGITransport(app=get_application())
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            response = await client.post(
                "/mcp",
                json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}},
                headers={
                    "Authorization": f"Bearer {token}",
                    "Accept": "application/json, text/event-stream",
                },
                timeout=60,
            )
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()["result"]

    async def _call(self, user, name: str, arguments: dict[str, Any]) -> tuple[bool, Any]:
        result = await self._rpc(user, "tools/call", {"name": name, "arguments": arguments})
        text = result["content"][0]["text"]
        if result.get("isError"):
            return False, text
        return True, json.loads(text)

    async def test_tools_list_uses_task_names_and_hints(self):
        result = await self._rpc(self.member, "tools/list")
        tools = {tool["name"]: tool for tool in result["tools"]}
        self.assertIn("attendance_clock_in", tools)
        self.assertIn("trip_request", tools)
        self.assertFalse(any(name.startswith("get_api_") for name in tools))
        self.assertTrue(tools["approval_decide"]["annotations"]["destructiveHint"])
        self.assertTrue(tools["mail_send"]["annotations"]["openWorldHint"])
        self.assertTrue(tools["record_query"]["annotations"]["readOnlyHint"])

    async def test_member_requests_and_only_manager_decides(self):
        workspace_id = self.workspace.id
        ok, item = await self._call(
            self.member,
            "trip_request",
            {"body": {"workspace_id": workspace_id, "destination": "부산", "start_date": "2026-12-10"}},
        )
        self.assertTrue(ok, item)
        self.assertEqual(item["employee"]["title"], "이멤버")

        ok, error = await self._call(
            self.member,
            "approval_decide",
            {
                "body": {
                    "workspace_id": workspace_id,
                    "kind": "trip",
                    "record_id": item["record_id"],
                    "decision": "승인",
                }
            },
        )
        self.assertFalse(ok)
        self.assertIn("403", error)

        ok, error = await self._call(
            self.owner,
            "record_update",
            {
                "path_params": {"record_id": item["record_id"]},
                "body": {"values": {"approval_status": "승인"}},
            },
        )
        self.assertFalse(ok)
        self.assertIn("403", error)

        ok, decided = await self._call(
            self.owner,
            "approval_decide",
            {
                "body": {
                    "workspace_id": workspace_id,
                    "kind": "trip",
                    "record_id": item["record_id"],
                    "decision": "승인",
                }
            },
        )
        self.assertTrue(ok, decided)
        self.assertEqual(decided["status"], "승인")

        ok, me = await self._call(self.member, "me", {})
        self.assertTrue(ok, me)
        self.assertEqual(set(me) - {"email", "name", "nickname", "is_employee", "unread_notification_count"}, set())

    async def test_media_upload_tools(self):
        result = await self._rpc(self.member, "tools/list")
        tools = {tool["name"]: tool for tool in result["tools"]}
        attachment = tools["document_upload_attachment"]
        self.assertEqual(attachment["_meta"]["openai/fileParams"], ["files"])
        self.assertIn("files", attachment["inputSchema"]["properties"])
        self.assertNotIn("openai/fileParams", tools["document_upload_link"]["_meta"])

        path_params = {"workspace_id": self.workspace.id}
        ok, link = await self._call(
            self.member,
            "document_upload_link",
            {"path_params": path_params, "body": {"space_kind": "shared"}},
        )
        self.assertTrue(ok, link)
        self.assertEqual(link["location"], "공유 문서함")
        self.assertIn("/media/upload/", link["url"])
        self.assertTrue(link["direct_url"].endswith("/file"))

        # 최상위 files가 API까지 가고, 허용하지 않은 주소는 서버가 열지 않습니다.
        ok, saved = await self._call(
            self.member,
            "document_upload_attachment",
            {
                "files": [{"download_url": "https://127.0.0.1/a", "file_id": "file_1", "file_name": "a.png"}],
                "path_params": path_params,
            },
        )
        self.assertTrue(ok, saved)
        self.assertEqual(saved["location"], "내 문서함")
        self.assertEqual(saved["saved"], [])
        self.assertEqual(saved["failed"][0]["file_name"], "a.png")

        with patch("document.storage.get_s3_client") as client:
            ok, text = await self._call(
                self.member,
                "document_save_text",
                {
                    "path_params": path_params,
                    "body": {"file_name": "test.txt", "content": "test1234", "space_kind": "shared"},
                },
            )
        self.assertTrue(ok, text)
        self.assertEqual(text["original_filename"], "test.txt")
        self.assertEqual(client.return_value.put_object.call_args.kwargs["Body"], b"test1234")
