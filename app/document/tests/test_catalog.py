from django.test import SimpleTestCase

from mcp_server.catalog import PUBLIC_ENDPOINTS, build_catalog, tool_safety
from mcp_server.server import _meta


class DocumentCatalogTests(SimpleTestCase):
    def test_document_reads_and_download_are_exposed(self):
        endpoints = {(spec.method, spec.path) for spec in build_catalog()}
        expected = {
            ("GET", "/api/v1/document/{workspace_id}/space"),
            ("GET", "/api/v1/document/{workspace_id}/folder"),
            ("GET", "/api/v1/document/{workspace_id}/file"),
            ("GET", "/api/v1/document/{workspace_id}/file/search"),
            ("GET", "/api/v1/document/{workspace_id}/file/{file_id}"),
            ("GET", "/api/v1/document/{workspace_id}/file/{file_id}/mail"),
            ("POST", "/api/v1/document/{workspace_id}/file/{file_id}/download"),
        }
        self.assertTrue(expected <= endpoints)
        self.assertTrue(expected <= PUBLIC_ENDPOINTS)
        self.assertNotIn(
            ("DELETE", "/api/v1/document/{workspace_id}/file/{file_id}"),
            endpoints,
        )
        self.assertNotIn(
            ("POST", "/api/v1/document/{workspace_id}/file/{file_id}/reindex"),
            endpoints,
        )
        self.assertFalse(any(path.startswith("/api/v1/document-link") for _m, path in endpoints))

    def test_upload_tools_are_exposed_as_non_destructive_writes(self):
        specs = {spec.name: spec for spec in build_catalog()}
        for name in (
            "document_upload_link",
            "document_upload_attachment",
            "document_save_text",
            "document_upload",
            "document_register",
        ):
            safety = tool_safety(specs[name].method, specs[name].path)
            self.assertFalse(safety["read_only"], name)
            self.assertFalse(safety["destructive"], name)
            self.assertFalse(safety["open_world"], name)

    def test_generated_files_are_saved_before_showing_link(self):
        specs = {spec.name: spec for spec in build_catalog()}
        link = specs["document_upload_link"].description
        self.assertIn("바로 저장할 수 없을 때만", link)
        self.assertIn("document_upload_attachment를", link)
        self.assertIn("'<direct_url>'", link)
        attachment = specs["document_upload_attachment"].description
        self.assertIn("이 도구를 먼저", attachment)
        self.assertIn("ChatGPT가 이 대화에서 만든 파일", attachment)
        names = list(specs)
        self.assertLess(
            names.index("document_upload_attachment"), names.index("document_upload_link")
        )

    def test_attachment_tool_follows_chatgpt_file_contract(self):
        spec = {spec.name: spec for spec in build_catalog()}["document_upload_attachment"]
        self.assertEqual(_meta(spec)["openai/fileParams"], ["files"])
        schema = spec.input_schema
        self.assertEqual(set(schema["required"]), {"files", "path_params"})
        self.assertNotIn("files", schema["properties"]["body"]["properties"])
        item = schema["properties"]["files"]["items"]
        self.assertEqual(
            set(item["properties"]), {"download_url", "file_id", "mime_type", "file_name"}
        )
        self.assertEqual(set(item["required"]), {"download_url", "file_id"})
        for value in item["properties"].values():
            self.assertEqual(value["type"], "string")

    def test_document_tools_explain_media_and_download_url(self):
        specs = {spec.path: spec for spec in build_catalog()}
        search = specs["/api/v1/document/{workspace_id}/file/search"]
        detail = specs["/api/v1/document/{workspace_id}/file/{file_id}"]
        download = specs["/api/v1/document/{workspace_id}/file/{file_id}/download"]
        self.assertIn("kind", search.input_schema["properties"]["query"]["properties"])
        for spec in (search, detail):
            self.assertIn("extracted_text", spec.description)
            self.assertIn("media_kind", spec.description)
            self.assertIn("개인 문서함 미디어", spec.description)
        self.assertNotIn("데이터를 만들 수 있습니다", download.description)
        self.assertIn("30분", download.description)
        self.assertIn("다운로드 이력", download.description)
        self.assertIn("extracted_text", download.description)
