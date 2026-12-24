from django.test import SimpleTestCase

from mcp_server.catalog import (
    TOOLS,
    VIEW_COUNT_GETS,
    build_catalog,
    tool_safety,
)
from mcp_server.server import SERVER_INSTRUCTIONS, _annotations, _meta

# 공개 도구가 바뀌면 이 목록과 docs/workspace.md의 MCP 표를 함께 고칩니다.
EXPECTED_TOOLS = {
    "me",
    "notice_list",
    "notice_get",
    "notification_list",
    "notification_unread_count",
    "workspace_list",
    "workspace_get",
    "member_list",
    "database_list",
    "database_get",
    "template_list",
    "record_query",
    "record_get",
    "record_create",
    "record_update",
    "workspace_search",
    "record_comment_list",
    "record_comment_create",
    "record_activity",
    "page_list",
    "page_get",
    "page_block_list",
    "page_create",
    "page_block_create",
    "dashboard_summary",
    "dashboard_activity",
    "dashboard_leave",
    "attendance_today",
    "attendance_clock_in",
    "attendance_clock_out",
    "trip_return",
    "overtime_request",
    "leave_balance",
    "leave_balances",
    "leave_preview",
    "leave_request",
    "leave_policy",
    "leave_grants",
    "trip_request",
    "trip_cancel",
    "trip_cancel_status",
    "expense_request",
    "purchase_request",
    "approval_pending",
    "approval_decide",
    "workbot_list",
    "workbot_stats",
    "workbot_runs",
    "workbot_create",
    "workbot_update",
    "workbot_run",
    "workbot_run_confirm",
    "document_spaces",
    "document_folders",
    "document_files",
    "document_search",
    "document_get",
    "document_mail_history",
    "document_download",
    "document_upload_link",
    "document_upload_attachment",
    "document_save_text",
    "document_upload",
    "document_register",
    "mail_accounts",
    "mail_list",
    "mail_search",
    "mail_folders",
    "mail_get",
    "mail_attachment_download",
    "mail_upload_link",
    "mail_uploads",
    "mail_send",
    "estimate_draft",
    "estimate_from_instruction",
    "estimate_pdf",
    "estimate_send",
    "repair_draft",
    "repair_from_instruction",
    "repair_issue",
    "repair_list",
    "repair_pdf",
    "repair_send",
    "web_search",
}


class CatalogTests(SimpleTestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.specs = build_catalog()
        cls.by_name = {spec.name: spec for spec in cls.specs}
        cls.endpoints = {(spec.method, spec.path) for spec in cls.specs}

    def test_exact_tool_set(self):
        self.assertEqual(set(self.by_name), EXPECTED_TOOLS)
        self.assertEqual({tool.name for tool in TOOLS}, EXPECTED_TOOLS)
        self.assertEqual(len(self.specs), len(TOOLS))

    def test_tool_names_are_unique_and_short(self):
        names = [spec.name for spec in self.specs]
        self.assertEqual(len(names), len(set(names)))
        for name in names:
            self.assertRegex(name, r"^[a-z][a-z_]{1,40}$")
            self.assertFalse(name.startswith(("get_api", "post_api")), name)

    def test_titles_drop_audience_tag(self):
        for spec in self.specs:
            self.assertFalse(spec.summary.startswith("["), spec.summary)

    def test_no_delete_put_or_admin_management(self):
        for method, path in self.endpoints:
            self.assertIn(method, {"GET", "POST", "PATCH"}, path)
            self.assertNotIn("{user_id}", path)
        patches = {path for method, path in self.endpoints if method == "PATCH"}
        self.assertEqual(
            patches,
            {"/api/v1/workspace/record/{record_id}", "/api/v1/workbot/{workbot_id}"},
        )
        forbidden = {
            ("POST", "/api/v1/auth/login"),
            ("PATCH", "/api/v1/auth/me"),
            ("POST", "/api/v1/auth/admin-signup"),
            ("POST", "/api/v1/employee/resign"),
            ("POST", "/api/v1/employee/reinstate"),
            ("POST", "/api/v1/leave/grant"),
            ("PUT", "/api/v1/leave/policy"),
            ("POST", "/api/v1/leave/decide"),
            ("POST", "/api/v1/attendance/overtime/decide"),
            ("POST", "/api/v1/workspace/{workspace_id}/member"),
            ("GET", "/api/v1/workspace/{workspace_id}/member/manage"),
            ("PUT", "/api/v1/workspace/page/{page_id}/block"),
            ("POST", "/api/v1/workspace/page/{page_id}/restore"),
            ("POST", "/api/v1/workspace/record/{record_id}/restore"),
            ("POST", "/api/v1/workbot/draft"),
            ("GET", "/api/v1/dashboard/mail"),
            ("GET", "/api/v1/notification/read-all"),
            ("GET", "/api/v1/notification/test"),
            ("PUT", "/api/v1/mail/account"),
            ("GET", "/api/v1/mail/representative"),
            ("PUT", "/api/v1/mail/representative"),
            ("POST", "/api/v1/mail/send/files"),
            ("GET", "/api/v1/mail/messages/{uid}/attachments/{part_id}"),
            ("POST", "/api/v1/document/{workspace_id}/file/{file_id}/upload"),
            ("POST", "/api/v1/document/{workspace_id}/file/{file_id}/content"),
            ("POST", "/api/v1/estimate/documents"),
            ("POST", "/api/v1/estimate/documents/pdf"),
            ("POST", "/api/v1/repair/statements/{statement_id}/cancel"),
            ("GET", "/api/v1/repair/statements/{statement_id}/pdf"),
        }
        self.assertFalse(forbidden & self.endpoints, forbidden & self.endpoints)
        self.assertFalse(any(path.startswith("/api/v1/agent") for _m, path in self.endpoints))
        self.assertFalse(
            any(path.startswith("/api/v1/auth") and path != "/api/v1/auth/me" for _m, path in self.endpoints)
        )

    def test_annotations_follow_kind(self):
        kinds = {tool.name: tool.kind for tool in TOOLS}
        for spec in self.specs:
            safety = tool_safety(spec.method, spec.path)
            annotations = _annotations(spec)
            meta = _meta(spec)["justifications"]
            self.assertEqual(annotations.read_only_hint, safety["read_only"])
            self.assertEqual(annotations.open_world_hint, safety["open_world"])
            self.assertEqual(annotations.destructive_hint, safety["destructive"])
            self.assertEqual(annotations.idempotent_hint, safety["read_only"])
            for key in ("read_only_justification", "open_world_justification", "destructive_justification"):
                self.assertTrue(meta[key])
            kind = kinds[spec.name]
            if kind == "decide":
                self.assertTrue(safety["destructive"], spec.name)
                self.assertFalse(safety["read_only"], spec.name)
            elif kind == "send":
                self.assertTrue(safety["open_world"], spec.name)
                self.assertTrue(safety["destructive"], spec.name)
            elif kind == "write":
                self.assertFalse(safety["read_only"], spec.name)
                self.assertFalse(safety["destructive"], spec.name)
            elif (spec.method, spec.path) in VIEW_COUNT_GETS:
                self.assertFalse(safety["read_only"])
            elif spec.method == "GET":
                self.assertTrue(safety["read_only"], spec.name)
                self.assertFalse(safety["destructive"], spec.name)

    def test_manager_and_send_tools_explain_confirmation(self):
        decide = self.by_name["approval_decide"]
        self.assertIn("관리자·소유자 전용", decide.description)
        self.assertIn("사용자에게 확인", decide.description)
        self.assertIn("관리자·소유자 전용", self.by_name["leave_balances"].description)
        for name in ("mail_send", "estimate_send", "repair_send"):
            self.assertIn("확인을 받은 뒤 한 번만", self.by_name[name].description)
        self.assertIn("멤버 규칙", self.by_name["record_update"].description)
        self.assertIn("만든 사람이나", self.by_name["workbot_update"].description)

    def test_mail_send_accepts_attachment_references(self):
        body = self.by_name["mail_send"].input_schema["properties"]["body"]
        item = body["properties"]["attachments"]["items"]
        self.assertEqual(item["properties"]["source"]["enum"], ["mail", "document", "upload"])
        self.assertIn("part_id", item["properties"])
        self.assertIn("file_id", item["properties"])
        self.assertIn("upload_key", item["properties"])
        self.assertNotIn("attachments", body["required"])

    def test_send_tools_can_choose_the_company_account(self):
        for name in ("mail_send", "estimate_send", "repair_send"):
            spec = self.by_name[name]
            body = spec.input_schema["properties"]["body"]
            self.assertEqual(body["properties"]["send_as"]["enum"], ["me", "representative"], name)
            self.assertNotIn("send_as", body["required"], name)
            self.assertIn("representative로", spec.description, name)
        self.assertIn("representatives", self.by_name["mail_accounts"].description)
        self.assertIn("send_as", SERVER_INSTRUCTIONS)

    def test_pc_files_go_through_a_temporary_mail_upload(self):
        link = self.by_name["mail_upload_link"]
        self.assertEqual((link.method, link.path), ("POST", "/api/v1/mail/upload-link"))
        self.assertIn("direct_url", link.description)
        self.assertIn("문서함에는 저장하지 않고", link.description)
        self.assertTrue(tool_safety("GET", "/api/v1/mail/uploads")["read_only"])
        self.assertIn("source upload", self.by_name["mail_send"].description)
        self.assertIn("mail_upload_link", SERVER_INSTRUCTIONS)
        # 로그인 없이 여는 링크 경로는 도구로 열지 않습니다.
        self.assertFalse(any(path.startswith("/api/v1/mail-link") for _method, path in self.endpoints))

    def test_mail_search_and_attachment_download(self):
        search = self.by_name["mail_search"]
        query = search.input_schema["properties"]["query"]["properties"]
        self.assertLessEqual({"sender", "subject", "start_date", "end_date", "before_uid"}, set(query))
        self.assertIn("next_before_uid", search.description)
        download = self.by_name["mail_attachment_download"]
        self.assertEqual(set(download.input_schema["properties"]["path_params"]["required"]), {"uid", "part_id"})
        self.assertIn("folder", download.input_schema["properties"]["query"]["properties"])
        self.assertIn("30분", download.description)
        for name in ("mail_search", "mail_attachment_download"):
            self.assertTrue(tool_safety(self.by_name[name].method, self.by_name[name].path)["read_only"], name)
            self.assertNotIn("데이터를 만들 수 있습니다", self.by_name[name].description)
            self.assertIn(name, SERVER_INSTRUCTIONS)

    def test_server_instructions_state_permission_rules(self):
        self.assertNotIn("메일을 보내지 않습니다", SERVER_INSTRUCTIONS)
        self.assertIn("approval_decide", SERVER_INSTRUCTIONS)
        self.assertIn("다른 임직원", SERVER_INSTRUCTIONS)

    def test_auth_me_tells_email_and_name_without_user_id(self):
        spec = self.by_name["me"]
        self.assertIn("email", spec.description)
        self.assertIn("정수 사용자 id", spec.description)

    def test_view_count_get_is_flagged(self):
        spec = self.by_name["notice_get"]
        self.assertIn("조회수를 1", spec.description)

    def test_workspace_search_and_query_are_reads(self):
        for name in ("workspace_search", "record_query"):
            spec = self.by_name[name]
            safety = tool_safety(spec.method, spec.path)
            self.assertTrue(safety["read_only"], name)
            self.assertNotIn("데이터를 만들 수 있습니다", spec.description)
        self.assertIn("문서 페이지", self.by_name["workspace_search"].description)

    def test_repair_tools_explain_stock(self):
        issue = self.by_name["repair_issue"].description
        self.assertIn("재고에서 빠집니다", issue)
        self.assertIn("확인을 받은 뒤 한 번만", issue)
        self.assertIn("재고는 바꾸지 않습니다", self.by_name["repair_draft"].description)

    def test_estimate_json_tools(self):
        spec = self.by_name["estimate_draft"]
        self.assertIn("docx_base64", spec.description)
        self.assertIn("devices", spec.input_schema["properties"]["body"]["properties"])
        safety = tool_safety(spec.method, spec.path)
        self.assertFalse(safety["read_only"])
        self.assertFalse(safety["destructive"])
        self.assertIn("저장소에는 쓰지 않습니다", safety["justifications"]["read_only_justification"])
        self.assertIn("pdf_base64", self.by_name["estimate_pdf"].description)

    def test_web_search_is_open_world_read(self):
        spec = self.by_name["web_search"]
        self.assertIn("query", spec.input_schema["properties"]["body"]["properties"])
        safety = tool_safety(spec.method, spec.path)
        self.assertTrue(safety["read_only"])
        self.assertTrue(safety["open_world"])
        self.assertFalse(safety["destructive"])

    def test_approval_decide_schema(self):
        body = self.by_name["approval_decide"].input_schema["properties"]["body"]
        self.assertEqual(set(body["required"]), {"workspace_id", "kind", "record_id", "decision"})
        self.assertEqual(body["properties"]["decision"]["enum"], ["승인", "반려"])
        self.assertIn("trip", body["properties"]["kind"]["enum"])
        self.assertIn("trip_cancel", body["properties"]["kind"]["enum"])

    def test_trip_cancel_tools(self):
        cancel = self.by_name["trip_cancel"]
        self.assertEqual((cancel.method, cancel.path), ("POST", "/api/v1/approval/trip/{record_id}/cancel"))
        self.assertIn("record_id", cancel.input_schema["properties"]["path_params"]["properties"])
        self.assertIn("사용자에게 확인", cancel.description)
        status = self.by_name["trip_cancel_status"]
        self.assertTrue(tool_safety(status.method, status.path)["read_only"])
        self.assertIn("trip_cancel", SERVER_INSTRUCTIONS)

    def test_request_tools_are_own_writes(self):
        for name in ("attendance_clock_in", "attendance_clock_out", "trip_return", "trip_request", "trip_cancel", "expense_request", "purchase_request", "leave_request"):
            spec = self.by_name[name]
            safety = tool_safety(spec.method, spec.path)
            self.assertFalse(safety["read_only"], name)
            self.assertFalse(safety["destructive"], name)
            self.assertIn("본인", spec.description, name)
        trip = self.by_name["trip_request"].input_schema["properties"]["body"]
        self.assertIn("start_date", trip["required"])
        self.assertNotIn("applicant", trip["properties"])
