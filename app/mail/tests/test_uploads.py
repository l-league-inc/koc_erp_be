import email
import tempfile
from datetime import timedelta
from email import policy
from unittest.mock import MagicMock, patch
from urllib.parse import urlsplit

from asgiref.sync import sync_to_async
from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from django.utils import timezone
from ninja.errors import HttpError

from mail import service, uploads
from mail.crypto import encrypt_secret
from mail.models import MailUpload, UserMailAccount
from user.utils import get_access_token

User = get_user_model()


class FakeStorage:
    """S3 대신 메모리에 둡니다."""

    def __init__(self) -> None:
        self.objects: dict[str, bytes] = {}

    def put(self, content: bytes, object_key: str, _content_type: str) -> None:
        self.objects[object_key] = content

    def put_path(self, path: str, object_key: str, _content_type: str) -> None:
        with open(path, "rb") as handle:
            self.objects[object_key] = handle.read()

    def download(self, object_key: str, suffix: str) -> str:
        handle = tempfile.NamedTemporaryFile(delete=False, suffix=suffix)
        handle.write(self.objects[object_key])
        handle.close()
        return handle.name

    def delete(self, object_key: str) -> None:
        self.objects.pop(object_key, None)


class MailUploadTests(TestCase):
    def setUp(self):
        self.user = self._user("sender@example.com")
        self.coworker = self._user("coworker@example.com")
        UserMailAccount.objects.create(
            user=self.user, username="in@koc-energy.co.kr", password_encrypted=encrypt_secret("pw"), is_verified=True
        )
        self.storage = FakeStorage()
        self.smtp = MagicMock()
        imap = MagicMock()
        imap.list.return_value = ("OK", [b'(\\HasNoChildren \\Sent) "/" "Sent Messages"'])
        imap.select.return_value = ("OK", [b"1"])
        imap.uid.return_value = ("OK", [b""])
        imap.append.return_value = ("OK", [b""])
        for target, value in (
            ("mail.uploads.upload_bytes", self.storage.put),
            ("mail.uploads.upload_from_path", self.storage.put_path),
            ("mail.uploads.delete_object", self.storage.delete),
            ("mail.attachments.download_to_temp", self.storage.download),
        ):
            patcher = patch(target, side_effect=value)
            patcher.start()
            self.addCleanup(patcher.stop)
        for target, client in (("mail.daum._smtp_login", self.smtp), ("mail.daum._imap_login", imap)):
            patcher = patch(target, return_value=client)
            patcher.start()
            self.addCleanup(patcher.stop)

    def _user(self, address: str):
        return User.objects.create_user(email=address, password="password1234!", status=User.UserStatusChoice.ACTIVE)

    def _headers(self) -> dict[str, str]:
        token, _expires = get_access_token({"user_id": self.user.id, "env": settings.DJANGO_ENV_NAME})
        return {"Authorization": f"Bearer {token}"}

    async def _link(self) -> dict:
        response = await self.async_client.post("/api/v1/mail/upload-link", headers=self._headers())
        self.assertEqual(response.status_code, 201, response.content)
        return response.json()

    async def _upload(self, link: dict, name: str, content: bytes, content_type: str = "application/pdf"):
        return await self.async_client.post(
            urlsplit(link["direct_url"]).path,
            data={"file": SimpleUploadedFile(name, content, content_type=content_type)},
        )

    async def _send(self, *attachments: dict):
        return await self.async_client.post(
            "/api/v1/mail/send",
            data={
                "to": ["lab@example.com"],
                "subject": "시험 의뢰",
                "body": "첨부드립니다.",
                "attachments": list(attachments),
            },
            content_type="application/json",
            headers=self._headers(),
        )

    def _sent(self) -> list[tuple[str, str, bytes]]:
        self.smtp.send_message.assert_called_once()
        raw = self.smtp.send_message.call_args.args[0].as_bytes()
        parsed = email.message_from_bytes(raw, policy=policy.default)
        return [
            (part.get_filename(), part.get_content_type(), part.get_payload(decode=True))
            for part in parsed.iter_attachments()
        ]

    def _stored(self, owner, *, key: str = "k1", expires_in: timedelta = timedelta(hours=1)) -> MailUpload:
        object_key = f"mail-uploads/{owner.id}/{key}/{MailUpload.all_objects.count()}"
        self.storage.objects[object_key] = b"stored"
        return MailUpload.objects.create(
            user=owner,
            upload_key=key,
            filename="스캔본.pdf",
            content_type="application/pdf",
            size=6,
            object_key=object_key,
            expires_at=timezone.now() + expires_in,
        )

    async def test_pc_files_are_uploaded_through_the_link_and_sent(self):
        link = await self._link()
        self.assertIn("/media/mail-upload/", link["url"])
        self.assertIn("/api/v1/mail-link/", link["direct_url"])
        self.assertEqual((link["expires_in"], link["keep_seconds"], link["max_count"]), (1800, 86400, 20))

        first = await self._upload(link, "K3600 방전시험 의뢰서.pdf", b"%PDF-scan")
        self.assertEqual(first.status_code, 201, first.content)
        self.assertEqual(first.json()["filename"], "K3600 방전시험 의뢰서.pdf")
        second = await self._upload(link, "시험 조건.hwp", b"hwp-body", "application/x-hwp")
        self.assertEqual(second.status_code, 201, second.content)
        # 문서함이 아니라 메일 첨부용 경로에만 저장합니다.
        self.assertTrue(all("/mail-uploads/" in key for key in self.storage.objects))

        listed = await self.async_client.get(
            f"/api/v1/mail/uploads?upload_key={link['upload_key']}", headers=self._headers()
        )
        names = ["K3600 방전시험 의뢰서.pdf", "시험 조건.hwp"]
        self.assertEqual([item["filename"] for item in listed.json()], names)
        page_files = await self.async_client.get(urlsplit(link["direct_url"]).path + "s")
        self.assertEqual(len(page_files.json()), 2)

        response = await self._send({"source": "upload", "upload_key": link["upload_key"]})
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(
            self._sent(),
            [
                ("K3600 방전시험 의뢰서.pdf", "application/pdf", b"%PDF-scan"),
                ("시험 조건.hwp", "application/x-hwp", b"hwp-body"),
            ],
        )
        self.assertEqual([item["filename"] for item in response.json()["attachments"]], names)
        self.assertEqual(response.json()["sent_folder"], "Sent Messages")

    async def test_one_file_by_id_and_no_duplicates(self):
        upload = await sync_to_async(self._stored)(self.user)
        response = await self._send(
            {"source": "upload", "upload_id": upload.id},
            {"source": "upload", "upload_key": "k1"},
        )
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(self._sent(), [("스캔본.pdf", "application/pdf", b"stored")])

    async def test_other_users_and_expired_uploads_cannot_be_attached(self):
        theirs = await sync_to_async(self._stored)(self.coworker, key="k2")
        expired = await sync_to_async(self._stored)(self.user, key="old", expires_in=timedelta(seconds=-1))
        for ref in (
            {"source": "upload", "upload_id": theirs.id},
            {"source": "upload", "upload_key": "k2"},
            {"source": "upload", "upload_id": expired.id},
            {"source": "upload", "upload_key": "nothing"},
        ):
            response = await self._send(ref)
            self.assertEqual(response.status_code, 404, ref)
        self.assertEqual((await self._send({"source": "upload"})).status_code, 400)
        listed = await self.async_client.get("/api/v1/mail/uploads?upload_key=k2", headers=self._headers())
        self.assertEqual(listed.json(), [])
        self.smtp.send_message.assert_not_called()

    async def test_link_limits_and_bad_links(self):
        link = await self._link()
        self.assertEqual((await self._upload(link, "빈.pdf", b"")).status_code, 400)
        with patch("mail.attachments.MAX_ATTACHMENTS", 1):
            self.assertEqual((await self._upload(link, "a.pdf", b"1")).status_code, 201)
            self.assertEqual((await self._upload(link, "b.pdf", b"1")).status_code, 400)
        with patch("mail.attachments.MAX_TOTAL_BYTES", 4):
            self.assertEqual((await self._upload(link, "c.pdf", b"12345")).status_code, 400)
        self.assertEqual(len(self.storage.objects), 1)

        bad = await self.async_client.post(
            "/api/v1/mail-link/forged/file", data={"file": SimpleUploadedFile("a.pdf", b"1")}
        )
        self.assertEqual(bad.status_code, 400)
        page = await self.async_client.get("/media/mail-upload/forged")
        self.assertEqual(page.status_code, 400)
        self.assertIn("링크가 올바르지 않습니다.", page.content.decode())

        await sync_to_async(User.objects.filter(id=self.user.id).update)(status=User.UserStatusChoice.SUSPENDED)
        self.assertEqual((await self._upload(link, "d.pdf", b"1")).status_code, 403)

    async def test_upload_page_is_private(self):
        link = await self._link()
        page = await self.async_client.get(urlsplit(link["url"]).path)
        self.assertEqual(page.status_code, 200)
        body = page.content.decode()
        self.assertIn("메일에 붙일 파일 올리기", body)
        self.assertIn("문서함에는 저장하지 않고 24시간 뒤 지웁니다", body)
        self.assertEqual(page["Cache-Control"], "no-store")
        self.assertIn("frame-ancestors 'none'", page["Content-Security-Policy"])

    def test_purge_removes_expired_files_from_storage_and_rows(self):
        kept = self._stored(self.user)
        expired = self._stored(self.user, key="old", expires_in=timedelta(seconds=-1))
        with patch("mail.uploads.delete_object", side_effect=HttpError(502, "fail")):
            self.assertEqual(uploads.purge_expired(), 0)
        self.assertTrue(MailUpload.all_objects.filter(id=expired.id).exists())
        self.assertEqual(uploads.purge_expired(), 1)
        self.assertFalse(MailUpload.all_objects.filter(id=expired.id).exists())
        self.assertNotIn(expired.object_key, self.storage.objects)
        self.assertIn(kept.object_key, self.storage.objects)

    def test_draft_lists_each_uploaded_file(self):
        first = self._stored(self.user)
        second = self._stored(self.user)
        described = service.describe_attachments(self.user, [{"source": "upload", "upload_key": "k1"}])
        self.assertEqual([item["upload_id"] for item in described], [first.id, second.id])
        self.assertEqual(described[0]["filename"], "스캔본.pdf")
