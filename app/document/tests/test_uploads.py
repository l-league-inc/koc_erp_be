import hashlib
import time
import unicodedata
from contextlib import contextmanager
from unittest.mock import MagicMock, patch

import httpx
from asgiref.sync import sync_to_async
from botocore.exceptions import ClientError
from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import SimpleTestCase, TestCase, override_settings
from ninja.errors import HttpError

from document import uploads
from document.models import DocumentDownload, DocumentFile
from document.downloads import create_download_link, open_download_link
from document.utils import create_folder, delete_file, ensure_spaces
from user.utils import get_access_token
from workspace.models import Workspace, WorkspaceMember

User = get_user_model()
CHAT_URL = "https://files.oaiusercontent.com/file-1?sig=abc"


def chat_file(name: str = "사진.png", url: str = CHAT_URL, mime: str = "image/png") -> dict:
    return {"download_url": url, "file_id": "file_1", "mime_type": mime, "file_name": name}


class AttachmentUrlTests(SimpleTestCase):
    def test_only_https_chatgpt_hosts(self):
        self.assertTrue(uploads.is_attachment_url(CHAT_URL))
        self.assertTrue(uploads.is_attachment_url("https://oaiusercontent.com/a"))
        for url in (
            "http://files.oaiusercontent.com/a",
            "https://oaiusercontent.com.evil.example/a",
            "https://eviloaiusercontent.com/a",
            "https://files.oaiusercontent.com:8443/a",
            "https://files.oaiusercontent.com:bad/a",
            "https://files.oaiusercontent.com@169.254.169.254/a",
            "https://user:pw@files.oaiusercontent.com/a",
            "https://169.254.169.254/latest/meta-data",
            "file:///etc/passwd",
            "",
        ):
            self.assertFalse(uploads.is_attachment_url(url), url)


class MediaUploadTests(TestCase):
    def setUp(self):
        self.member = self._user("media-member@example.com")
        self.other = self._user("media-other@example.com")
        self.outsider = self._user("media-outsider@example.com")
        self.workspace = Workspace.objects.create(name="미디어회사", slug="media-co")
        for user in (self.member, self.other):
            WorkspaceMember.objects.create(
                workspace=self.workspace, user=user, role=WorkspaceMember.Role.MEMBER
            )
        self.s3 = MagicMock()
        self.s3.generate_presigned_url.return_value = "https://bucket.example/put"
        patcher = patch("document.storage.get_s3_client", return_value=self.s3)
        patcher.start()
        self.addCleanup(patcher.stop)

    def _user(self, email: str):
        return User.objects.create_user(
            email=email, password="password1234!", status=User.UserStatusChoice.ACTIVE
        )

    def _headers(self, user, *, mcp: bool = False) -> dict[str, str]:
        token, _expires = get_access_token({"user_id": user.id, "env": settings.DJANGO_ENV_NAME})
        headers = {"Authorization": f"Bearer {token}"}
        if mcp:
            headers["X-KOC-Client"] = "mcp"
        return headers

    def _link(self, user=None, folder_id=None, space_kind="shared") -> dict:
        return uploads.create_upload_link(
            user or self.member, self.workspace.id, folder_id, space_kind
        )

    @staticmethod
    def _token(link: dict) -> str:
        return link["url"].rsplit("/", 1)[-1]

    def _upload(self, token: str, name: str, size: int = 5) -> dict:
        ticket = uploads.create_link_ticket(token, name, "", size)
        self.s3.head_object.return_value = {"ContentLength": size}
        return uploads.complete_link_upload(ticket["ticket"])

    @contextmanager
    def _chat(self, *contents: bytes, status: int = 200):
        """ChatGPT 첨부 주소 응답을 차례대로 흉내 냅니다."""
        responses = [httpx.Response(status, content=content) for content in contents]

        @contextmanager
        def stream(*_args, **_kwargs):
            yield responses.pop(0)

        with patch("document.uploads.httpx.stream", side_effect=stream) as mocked:
            yield mocked

    # 업로드 링크

    def test_link_defaults_to_space_root_and_names_location(self):
        shared = self._link()
        self.assertEqual(shared["location"], "공유 문서함")
        self.assertEqual(shared["expires_in"], 1800)
        self.assertTrue(shared["url"].startswith(f"{settings.BASE_URL}/media/upload/"))
        self.assertEqual(self._link(space_kind="personal")["location"], "내 문서함")
        folder = create_folder(self.member, self.workspace.id, shared["folder_id"], "현장 사진")
        self.assertEqual(self._link(folder_id=folder["id"])["location"], "공유 문서함/현장 사진")

    def test_link_needs_membership_and_visible_folder(self):
        with self.assertRaises(HttpError) as denied:
            self._link(user=self.outsider)
        self.assertEqual(denied.exception.status_code, 403)
        personal = ensure_spaces(self.member, self.workspace.id)[1]
        with self.assertRaises(HttpError) as hidden:
            self._link(user=self.other, folder_id=personal["root_folder_id"])
        self.assertEqual(hidden.exception.status_code, 404)

    def test_link_upload_registers_file_for_link_owner(self):
        token = self._token(self._link())
        saved = self._upload(token, unicodedata.normalize("NFD", "현장.mp4"))
        self.assertEqual(saved["original_filename"], "현장.mp4")
        self.assertEqual(saved["content_type"], "video/mp4")
        file = DocumentFile.objects.get(id=saved["id"])
        self.assertEqual(file.uploaded_by_id, self.member.id)

        again = self._upload(token, "현장.mp4")
        self.assertEqual(again["original_filename"], "현장 (2).mp4")

    def test_ticket_cannot_be_registered_twice_or_without_upload(self):
        token = self._token(self._link())
        ticket = uploads.create_link_ticket(token, "a.txt", "text/plain", 5)["ticket"]
        self.s3.head_object.side_effect = ClientError({"Error": {"Code": "404"}}, "HeadObject")
        with self.assertRaises(HttpError) as missing:
            uploads.complete_link_upload(ticket)
        self.assertEqual(missing.exception.status_code, 400)
        self.s3.head_object.side_effect = None
        self.s3.head_object.return_value = {"ContentLength": 6}
        with self.assertRaises(HttpError) as resized:
            uploads.complete_link_upload(ticket)
        self.assertEqual(resized.exception.status_code, 400)
        self.s3.head_object.return_value = {"ContentLength": 5}
        uploads.complete_link_upload(ticket)
        with self.assertRaises(HttpError):
            uploads.complete_link_upload(ticket)
        self.assertEqual(DocumentFile.objects.count(), 1)

    def test_link_stops_after_expiry_tampering_or_lost_access(self):
        token = self._token(self._link())
        with patch("django.core.signing.time.time", return_value=time.time() + 1801):
            with self.assertRaises(HttpError) as expired:
                uploads.open_upload_link(token)
        self.assertEqual(expired.exception.status_code, 410)
        with self.assertRaises(HttpError) as tampered:
            uploads.open_upload_link(token[:-1] + ("a" if token[-1] != "a" else "b"))
        self.assertEqual(tampered.exception.status_code, 400)
        # 링크 토큰을 등록 티켓으로 쓸 수 없습니다.
        with self.assertRaises(HttpError):
            uploads.complete_link_upload(token)

        self.member.status = User.UserStatusChoice.SUSPENDED
        self.member.save()
        with self.assertRaises(HttpError) as suspended:
            uploads.open_upload_link(token)
        self.assertEqual(suspended.exception.status_code, 403)
        self.member.status = User.UserStatusChoice.ACTIVE
        self.member.save()
        WorkspaceMember.objects.get(user=self.member).delete()
        with self.assertRaises(HttpError) as removed:
            uploads.open_upload_link(token)
        self.assertEqual(removed.exception.status_code, 403)

    async def test_page_and_link_api_work_without_login(self):
        link = await sync_to_async(self._link)()
        token = self._token(link)
        page = await self.async_client.get(f"/media/upload/{token}")
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, "공유 문서함")
        self.assertContains(page, "전 직원이 볼 수 있습니다")
        self.assertEqual(page["Referrer-Policy"], "no-referrer")
        self.assertEqual(page["Cache-Control"], "no-store")
        self.assertIn("script-src 'nonce-", page["Content-Security-Policy"])

        ticket = await self.async_client.post(
            f"/api/v1/document-link/{token}/ticket",
            {"file_name": "메모.txt", "content_type": "text/plain", "size": 5},
            content_type="application/json",
        )
        self.assertEqual(ticket.status_code, 200, ticket.content)
        self.s3.head_object.return_value = {"ContentLength": 5}
        saved = await self.async_client.post(
            "/api/v1/document-link/complete",
            {"ticket": ticket.json()["ticket"]},
            content_type="application/json",
        )
        self.assertEqual(saved.status_code, 201, saved.content)
        self.assertEqual(saved.json()["original_filename"], "메모.txt")

        broken = await self.async_client.get("/media/upload/nope")
        self.assertEqual(broken.status_code, 400)
        self.assertContains(broken, "링크가 올바르지 않습니다", status_code=400)

    def test_link_can_choose_another_folder_in_same_space_only(self):
        link = self._link()
        token = self._token(link)
        site = create_folder(self.member, self.workspace.id, link["folder_id"], "현장")
        photos = create_folder(self.member, self.workspace.id, site["id"], "사진")
        personal = ensure_spaces(self.member, self.workspace.id)[1]["root_folder_id"]

        root = uploads.browse_link_folder(token, None)
        self.assertIsNone(root["parent_id"])
        self.assertEqual(root["folders"], [{"id": site["id"], "name": "현장"}])
        inner = uploads.browse_link_folder(token, photos["id"])
        self.assertEqual(inner["location"], "공유 문서함/현장/사진")
        self.assertEqual((inner["parent_id"], inner["folders"]), (site["id"], []))

        ticket = uploads.create_link_ticket(token, "a.png", "", 5, photos["id"])["ticket"]
        self.s3.head_object.return_value = {"ContentLength": 5}
        saved = uploads.complete_link_upload(ticket)
        self.assertEqual(saved["path"], "현장/사진/a.png")

        # 본인 폴더라도 공유 링크로는 개인 문서함을 보거나 쓸 수 없습니다.
        for blocked in (
            lambda: uploads.browse_link_folder(token, personal),
            lambda: uploads.create_link_ticket(token, "a.png", "", 5, personal),
        ):
            with self.assertRaises(HttpError) as denied:
                blocked()
            self.assertEqual(denied.exception.status_code, 404)

    async def test_folder_api_needs_valid_link(self):
        token = self._token(await sync_to_async(self._link)())
        opened = await self.async_client.get(f"/api/v1/document-link/{token}/folder")
        self.assertEqual(opened.status_code, 200, opened.content)
        self.assertEqual(opened.json()["location"], "공유 문서함")
        broken = await self.async_client.get("/api/v1/document-link/nope/folder")
        self.assertEqual(broken.status_code, 400)

    # 다운로드 링크

    def _saved(self, space_kind: str = "shared") -> dict:
        return uploads.save_text(
            self.member, self.workspace.id, "견적서.txt", "내용", None, space_kind
        )

    async def test_download_link_survives_url_changes_by_chat_app(self):
        saved = await sync_to_async(self._saved)()
        created = await self.async_client.post(
            f"/api/v1/document/{self.workspace.id}/file/{saved['id']}/download",
            headers=self._headers(self.member, mcp=True),
        )
        self.assertEqual(created.status_code, 200, created.content)
        link = created.json()
        self.assertEqual(link["expires_in"], 1800)
        self.assertRegex(link["url"], rf"^{settings.BASE_URL}/media/download/[A-Za-z0-9_.-]+$")
        self.assertLess(len(link["url"]), 250)
        self.s3.generate_presigned_url.assert_not_called()

        signed = (
            "https://koc-erp.s3.amazonaws.com/koc%20erp/%EA%B2%AC.txt?response-content-disposition="
            "attachment%3B%20filename%2A%3DUTF-8%27%27%25EA%25B2%25AC.txt&X-Amz-Signature=abc"
        )
        self.s3.generate_presigned_url.return_value = signed
        path = link["url"].removeprefix(settings.BASE_URL)
        for opened_url in (path, f"{path}?utm_source=chatgpt.com"):
            opened = await self.async_client.get(opened_url)
            self.assertEqual(opened.status_code, 302)
            self.assertEqual(opened["Location"], signed)
            self.assertEqual(opened["Cache-Control"], "no-store")
            self.assertEqual(opened["Referrer-Policy"], "no-referrer")
        sources = await sync_to_async(list)(
            DocumentDownload.objects.filter(file_id=saved["id"]).values_list("source", flat=True)
        )
        self.assertEqual(sources, [DocumentDownload.Source.MCP])

    def test_download_link_checks_access_each_time(self):
        personal = self._saved("personal")
        with self.assertRaises(HttpError) as hidden:
            create_download_link(self.other, self.workspace.id, personal["id"])
        self.assertEqual(hidden.exception.status_code, 404)

        token = self._token(create_download_link(self.member, self.workspace.id, personal["id"]))
        self.assertTrue(open_download_link(token))
        with patch("django.core.signing.time.time", return_value=time.time() + 1801):
            with self.assertRaises(HttpError) as expired:
                open_download_link(token)
        self.assertEqual(expired.exception.status_code, 410)
        # 업로드 링크로는 파일을 받을 수 없습니다.
        with self.assertRaises(HttpError):
            open_download_link(self._token(self._link()))
        delete_file(self.member, self.workspace.id, personal["id"])
        with self.assertRaises(HttpError) as deleted:
            open_download_link(token)
        self.assertEqual(deleted.exception.status_code, 404)

    async def test_broken_download_link_shows_page(self):
        broken = await self.async_client.get("/media/download/nope")
        self.assertContains(broken, "링크가 올바르지 않습니다", status_code=400)

    # 링크로 바로 올리기

    async def _send_file(self, link: dict, name: str, content: bytes):
        path = link["direct_url"].removeprefix(settings.BASE_URL)
        return await self.async_client.post(
            path, {"file": SimpleUploadedFile(name, content, "application/octet-stream")}
        )

    async def test_direct_url_saves_generated_file_in_one_request(self):
        link = await sync_to_async(self._link)()
        self.assertTrue(link["direct_url"].startswith(f"{settings.BASE_URL}/api/v1/document-link/"))
        response = await self._send_file(link, "견적 보고서.docx", b"docx-bytes")
        self.assertEqual(response.status_code, 201, response.content)
        saved = response.json()
        self.assertEqual(saved["original_filename"], "견적 보고서.docx")
        self.assertEqual(saved["location"], "공유 문서함")
        self.assertIn("wordprocessingml", saved["content_type"])
        self.assertEqual(self.s3.put_object.call_args.kwargs["Body"], b"docx-bytes")
        file = await DocumentFile.objects.aget(id=saved["id"])
        self.assertEqual((file.size, file.uploaded_by_id), (10, self.member.id))
        self.assertEqual(file.content_hash, hashlib.sha256(b"docx-bytes").hexdigest())

        again = await self._send_file(link, "견적 보고서.docx", b"v2")
        self.assertEqual(again.json()["original_filename"], "견적 보고서 (2).docx")

    @override_settings(FILE_UPLOAD_MAX_MEMORY_SIZE=1)
    async def test_direct_url_streams_large_file_from_disk(self):
        link = await sync_to_async(self._link)()
        response = await self._send_file(link, "자료.xlsx", b"xlsx-bytes")
        self.assertEqual(response.status_code, 201, response.content)
        self.s3.upload_file.assert_called_once()
        self.s3.put_object.assert_not_called()

    async def test_direct_url_rejects_empty_large_and_lost_access(self):
        link = await sync_to_async(self._link)()
        empty = await self._send_file(link, "a.pdf", b"")
        self.assertEqual(empty.status_code, 400, empty.content)
        with patch.object(uploads, "MAX_ATTACHMENT_BYTES", 3):
            large = await self._send_file(link, "a.pdf", b"1234")
        self.assertEqual(large.status_code, 400)
        self.assertIn("100MB", large.json()["detail"])
        broken = await self._send_file({"direct_url": "/api/v1/document-link/nope/file"}, "a.pdf", b"1")
        self.assertEqual(broken.status_code, 400)
        await WorkspaceMember.objects.filter(user=self.member).adelete()
        removed = await self._send_file(link, "a.pdf", b"1")
        self.assertEqual(removed.status_code, 403)
        self.assertEqual(await DocumentFile.objects.acount(), 0)
        self.s3.put_object.assert_not_called()

    # 대화 첨부

    def test_attachments_are_saved_with_hash(self):
        with self._chat(b"png-bytes", b"other"):
            result = uploads.save_attachments(
                self.member,
                self.workspace.id,
                [chat_file("image.png"), chat_file("image.png")],
                None,
                "shared",
            )
        self.assertEqual(result["failed"], [])
        self.assertEqual(
            [item["original_filename"] for item in result["saved"]], ["image.png", "image (2).png"]
        )
        self.assertEqual(result["location"], "공유 문서함")
        file = DocumentFile.objects.get(id=result["saved"][0]["id"])
        self.assertEqual(file.size, 9)
        self.assertEqual(file.content_hash, hashlib.sha256(b"png-bytes").hexdigest())
        self.assertEqual(self.s3.upload_file.call_count, 2)

    def test_attachment_failure_keeps_other_files(self):
        with self._chat(b"ok") as stream:
            result = uploads.save_attachments(
                self.member,
                self.workspace.id,
                [chat_file("내부.png", url="https://169.254.169.254/x"), chat_file("정상.png")],
                None,
                "personal",
            )
        self.assertEqual(stream.call_count, 1)
        self.assertEqual([item["original_filename"] for item in result["saved"]], ["정상.png"])
        self.assertEqual(result["failed"][0]["file_name"], "내부.png")

    def test_attachment_limits(self):
        cases = (
            ({"MAX_ATTACHMENT_BYTES": 3}, b"1234", 200, "100MB"),
            ({"ATTACHMENT_DEADLINE_SECONDS": -1.0}, b"1234", 200, "시간"),
            ({"MAX_ATTACHMENTS": 10}, b"", 200, "빈 파일"),
            ({"MAX_ATTACHMENTS": 10}, b"gone", 403, "다시 첨부"),
        )
        for limits, content, status, message in cases:
            with self.subTest(message), self._chat(content, status=status):
                with patch.multiple(uploads, **limits):
                    result = uploads.save_attachments(
                        self.member, self.workspace.id, [chat_file()], None, "shared"
                    )
                self.assertEqual(result["saved"], [])
                self.assertIn(message, result["failed"][0]["detail"])
        self.assertEqual(DocumentFile.objects.count(), 0)
        self.s3.upload_file.assert_not_called()

    def test_attachment_without_name_gets_extension(self):
        with self._chat(b"x"):
            result = uploads.save_attachments(
                self.member, self.workspace.id, [chat_file(name="")], None, "shared"
            )
        self.assertEqual(result["saved"][0]["original_filename"], "첨부 1.png")

    # 텍스트 바로 저장

    def _save_text(self, name: str, content: str, user=None) -> dict:
        return uploads.save_text(
            user or self.member, self.workspace.id, name, content, None, "shared"
        )

    def test_text_is_saved_as_written(self):
        saved = self._save_text("test.txt", "test1234")
        self.assertEqual(saved["location"], "공유 문서함")
        self.assertEqual(self.s3.put_object.call_args.kwargs["Body"], b"test1234")
        file = DocumentFile.objects.get(id=saved["id"])
        self.assertEqual((file.size, file.content_type), (8, "text/plain"))
        self.assertEqual(file.content_hash, hashlib.sha256(b"test1234").hexdigest())
        self.assertEqual(
            self._save_text("test.txt", "다른 내용")["original_filename"], "test (2).txt"
        )

    def test_csv_opens_in_excel(self):
        self._save_text("목록.csv", "이름,수량\n볼트,3")
        body = self.s3.put_object.call_args.kwargs["Body"]
        self.assertTrue(body.startswith(b"\xef\xbb\xbf"))

    def test_text_rejects_other_formats_empty_large_and_outsider(self):
        for name, content in (
            ("보고서.docx", "본문"),
            ("이름만", "본문"),
            ("a.txt", "  "),
            ("a.txt", "\ud800"),
            ("a.txt", "a" * (uploads.MAX_TEXT_BYTES + 1)),
        ):
            with self.subTest(name), self.assertRaises(HttpError) as raised:
                self._save_text(name, content)
            self.assertEqual(raised.exception.status_code, 400)
        with self.assertRaises(HttpError) as denied:
            self._save_text("a.txt", "본문", user=self.outsider)
        self.assertEqual(denied.exception.status_code, 403)
        self.s3.put_object.assert_not_called()

    # MCP 등록

    async def test_mcp_register_requires_uploaded_object(self):
        link = await sync_to_async(self._link)()
        base = f"/api/v1/document/{self.workspace.id}"
        headers = self._headers(self.member, mcp=True)
        upload = await self.async_client.post(
            f"{base}/upload",
            {"folder_id": link["folder_id"], "file_name": "a.txt", "content_type": "text/plain", "size": 5},
            content_type="application/json",
            headers=headers,
        )
        body = {
            "folder_id": link["folder_id"],
            "object_key": upload.json()["object_key"],
            "original_filename": "a.txt",
            "content_type": "text/plain",
            "size": 5,
        }
        self.s3.head_object.side_effect = ClientError({"Error": {"Code": "404"}}, "HeadObject")
        missing = await self.async_client.post(
            f"{base}/file", body, content_type="application/json", headers=headers
        )
        self.assertEqual(missing.status_code, 400, missing.content)
        self.s3.head_object.side_effect = None
        self.s3.head_object.return_value = {"ContentLength": 5}
        saved = await self.async_client.post(
            f"{base}/file", body, content_type="application/json", headers=headers
        )
        self.assertEqual(saved.status_code, 201, saved.content)
