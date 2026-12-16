import email
import json
import os
import smtplib
import tempfile
from email import policy
from email.message import EmailMessage
from unittest.mock import MagicMock, patch

from asgiref.sync import sync_to_async
from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import SimpleTestCase, TestCase
from django.utils.datastructures import MultiValueDict
from ninja.errors import HttpError
from ninja.testing import TestAsyncClient

from document.models import DocumentFile, DocumentFolder, DocumentMailLog, DocumentSpace
from mail import attachments as outgoing
from mail.api import router
from mail.crypto import encrypt_secret
from mail.daum import send_message
from mail.models import UserMailAccount
from mail.servers import DAUM
from user.utils import get_access_token
from workspace.models import Workspace, WorkspaceMember

User = get_user_model()


def _received_mail() -> bytes:
    """part 1 본문, part 2 한글 PDF, part 3 전달된 메일(.eml)입니다."""
    message = EmailMessage()
    message["From"] = "client@example.com"
    message["To"] = "me@daum.net"
    message["Subject"] = "견적 요청"
    message.set_content("요청드립니다")
    message.add_attachment(
        b"%PDF-received", maintype="application", subtype="pdf", filename="견적 요청서.pdf"
    )
    inner = EmailMessage()
    inner["Subject"] = "inner"
    inner.set_content("inner body")
    message.add_attachment(inner)
    return message.as_bytes()


def _imap(raw: bytes) -> MagicMock:
    client = MagicMock()
    client.select.return_value = ("OK", [b"1"])
    client.uid.return_value = ("OK", [(b"1 (FLAGS (\\Seen) BODY[] {1}", raw), b")"])
    return client


class CleanValueTests(SimpleTestCase):
    def test_filename_drops_path_and_line_breaks(self):
        self.assertEqual(outgoing.clean_filename("C:\\docs\\견적\r\nBcc: x.pdf"), "견적Bcc: x.pdf")
        self.assertEqual(outgoing.clean_filename("../../etc/passwd"), "passwd")
        self.assertEqual(outgoing.clean_filename(""), "attachment")

    def test_mime_falls_back_when_unusable(self):
        self.assertEqual(outgoing.clean_mime("text/plain; charset=euc-kr", "a.txt"), "text/plain")
        self.assertEqual(outgoing.clean_mime("bad", "a.pdf"), "application/pdf")
        self.assertEqual(outgoing.clean_mime("a/b\r\nX: y", "a"), "application/octet-stream")
        self.assertEqual(outgoing.clean_mime("message/rfc822", "a.eml"), "application/octet-stream")


class SmtpFailureTests(SimpleTestCase):
    def _send(self, error: Exception) -> HttpError:
        client = MagicMock()
        client.send_message.side_effect = error
        with patch("mail.daum._smtp_login", return_value=client):
            with self.assertRaises(HttpError) as caught:
                send_message("id", "pw", DAUM, to=["a@example.com"], subject="s", body="b")
        return caught.exception

    def test_server_size_limit_is_a_clear_400(self):
        for error in (
            smtplib.SMTPSenderRefused(552, b"too big", "id@daum.net"),
            smtplib.SMTPDataError(552, b"too big"),
        ):
            raised = self._send(error)
            self.assertEqual(raised.status_code, 400)
            self.assertIn("한도", raised.message)

    def test_other_failures_are_502(self):
        for error in (smtplib.SMTPDataError(554, b"no"), TimeoutError("slow")):
            self.assertEqual(self._send(error).status_code, 502)


class SendAttachmentTests(TestCase):
    def setUp(self):
        self.client = TestAsyncClient(router)
        self.user = self._user("sender@example.com")
        self.coworker = self._user("coworker@example.com")
        UserMailAccount.objects.create(
            user=self.user,
            username="daumid",
            password_encrypted=encrypt_secret("secret"),
            is_verified=True,
        )
        self.workspace = Workspace.objects.create(name="메일회사", slug="mail-co")
        for user in (self.user, self.coworker):
            WorkspaceMember.objects.create(
                workspace=self.workspace, user=user, role=WorkspaceMember.Role.MEMBER
            )
        self.smtp = MagicMock()
        self.imap = _imap(_received_mail())
        for target, value in (("_smtp_login", self.smtp), ("_imap_login", self.imap)):
            patcher = patch(f"mail.daum.{target}", return_value=value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def _user(self, address: str):
        return User.objects.create_user(
            email=address, password="password1234!", status=User.UserStatusChoice.ACTIVE
        )

    def _document(self, *, owner=None, size: int = 3) -> DocumentFile:
        space = DocumentSpace.objects.create(
            workspace=self.workspace,
            kind=DocumentSpace.Kind.PERSONAL if owner else DocumentSpace.Kind.SHARED,
            owner=owner,
        )
        folder = DocumentFolder.objects.create(space=space, is_root=True)
        return DocumentFile.objects.create(
            folder=folder,
            original_filename="회사소개서.pdf",
            object_key=f"documents/{space.id}/a.pdf",
            content_type="application/pdf",
            size=size,
        )

    def _download(self, content: bytes):
        def fake(_object_key: str, suffix: str) -> str:
            handle = tempfile.NamedTemporaryFile(delete=False, suffix=suffix)
            handle.write(content)
            handle.close()
            self.temp_path = handle.name
            return handle.name

        return patch("mail.attachments.download_to_temp", side_effect=fake)

    def _headers(self) -> dict[str, str]:
        token, _expires = get_access_token(
            {"user_id": self.user.id, "env": settings.DJANGO_ENV_NAME}
        )
        return {"Authorization": f"Bearer {token}"}

    def _payload(self, *attachments: dict, **extra) -> dict:
        return {
            "to": ["b@example.com"],
            "subject": "자료 전달",
            "body": "첨부드립니다.",
            "attachments": list(attachments),
            **extra,
        }

    async def _post(self, *attachments: dict, **extra):
        return await self.client.post(
            "/send", json=self._payload(*attachments, **extra), headers=self._headers()
        )

    async def _post_files(self, payload: str, *files: SimpleUploadedFile):
        return await self.client.post(
            "/send/files",
            data={"payload": payload},
            FILES=MultiValueDict({"files": list(files)}),
            headers=self._headers(),
        )

    def _sent(self) -> list[tuple[str, str, bytes]]:
        """SMTP로 넘긴 메일을 바이트로 만들었다가 다시 읽습니다."""
        self.smtp.send_message.assert_called_once()
        raw = self.smtp.send_message.call_args.args[0].as_bytes()
        parsed = email.message_from_bytes(raw, policy=policy.default)
        return [
            (part.get_filename(), part.get_content_type(), part.get_payload(decode=True))
            for part in parsed.iter_attachments()
        ]

    async def test_received_mail_attachments_are_forwarded(self):
        response = await self._post(
            {"source": "mail", "uid": "7", "part_id": "3"},
            {"source": "mail", "uid": "7", "part_id": "2"},
        )
        self.assertEqual(response.status_code, 200, response.json())
        eml, pdf = self._sent()
        self.assertEqual(pdf, ("견적 요청서.pdf", "application/pdf", b"%PDF-received"))
        self.assertEqual(eml[:2], ("part-3.eml", "application/octet-stream"))
        self.assertIn(b"inner body", eml[2])
        self.assertEqual(
            response.json()["attachments"][1],
            {"filename": "견적 요청서.pdf", "content_type": "application/pdf", "size": 13},
        )
        # 같은 메일의 첨부 두 개는 원문을 한 번만 받습니다.
        self.assertEqual(self.imap.uid.call_count, 1)

    async def test_missing_part_stops_the_send(self):
        response = await self._post({"source": "mail", "uid": "7", "part_id": "9"})
        self.assertEqual(response.status_code, 404)
        self.smtp.send_message.assert_not_called()

    async def test_document_is_attached_and_logged_without_bcc(self):
        file = await self._make_document()
        with self._download(b"%PDF-doc"):
            response = await self._post(
                {"source": "document", "workspace_id": self.workspace.id, "file_id": file.id},
                cc=["c@example.com"],
                bcc=["hidden@example.com"],
            )
        self.assertEqual(response.status_code, 200, response.json())
        self.assertEqual(self._sent(), [("회사소개서.pdf", "application/pdf", b"%PDF-doc")])
        self.assertFalse(os.path.exists(self.temp_path))
        log = await DocumentMailLog.objects.aget(file=file)
        self.assertEqual(log.status, DocumentMailLog.Status.SENT)
        self.assertEqual(log.recipients, ["b@example.com", "c@example.com"])
        self.assertEqual(log.sender_id, self.user.id)
        self.assertIsNotNone(log.sent_at)

    async def test_failed_send_is_logged_as_failed(self):
        file = await self._make_document()
        self.smtp.send_message.side_effect = smtplib.SMTPDataError(554, b"no")
        with self._download(b"%PDF-doc"):
            response = await self._post(
                {"source": "document", "workspace_id": self.workspace.id, "file_id": file.id}
            )
        self.assertEqual(response.status_code, 502)
        log = await DocumentMailLog.objects.aget(file=file)
        self.assertEqual(log.status, DocumentMailLog.Status.FAILED)
        self.assertIsNone(log.sent_at)
        self.assertEqual(log.error, "메일 발송에 실패했습니다.")

    async def test_other_members_personal_document_is_not_found(self):
        file = await self._make_document(owner=self.coworker)
        with self._download(b"secret") as download:
            response = await self._post(
                {"source": "document", "workspace_id": self.workspace.id, "file_id": file.id}
            )
        self.assertEqual(response.status_code, 404)
        download.assert_not_called()
        self.smtp.send_message.assert_not_called()

    async def test_large_document_is_rejected_before_download(self):
        file = await self._make_document(size=outgoing.MAX_TOTAL_BYTES + 1)
        with self._download(b"x") as download:
            response = await self._post(
                {"source": "document", "workspace_id": self.workspace.id, "file_id": file.id}
            )
        self.assertEqual(response.status_code, 400)
        self.assertIn("25MB", response.json()["detail"])
        download.assert_not_called()

    async def test_actual_bytes_are_checked_when_recorded_size_is_wrong(self):
        file = await self._make_document(size=1)
        with self._download(b"12345678"), patch("mail.attachments.MAX_TOTAL_BYTES", 4):
            response = await self._post(
                {"source": "document", "workspace_id": self.workspace.id, "file_id": file.id}
            )
        self.assertEqual(response.status_code, 400)
        self.smtp.send_message.assert_not_called()

    async def test_incomplete_or_unknown_reference_is_rejected(self):
        self.assertEqual((await self._post({"source": "mail", "uid": "7"})).status_code, 400)
        self.assertEqual((await self._post({"source": "document", "file_id": 1})).status_code, 400)
        self.assertEqual((await self._post({"source": "url"})).status_code, 422)
        self.smtp.send_message.assert_not_called()

    async def test_uploaded_files_are_sent_with_received_attachment(self):
        payload = json.dumps(self._payload({"source": "mail", "uid": "7", "part_id": "2"}))
        response = await self._post_files(
            payload,
            SimpleUploadedFile("도면.dwg", b"dwg", content_type="application/octet-stream"),
            SimpleUploadedFile("메모.txt", "메모".encode(), content_type="text/plain"),
        )
        self.assertEqual(response.status_code, 200, response.json())
        self.assertEqual(
            self._sent(),
            [
                ("도면.dwg", "application/octet-stream", b"dwg"),
                ("메모.txt", "text/plain", "메모".encode()),
                ("견적 요청서.pdf", "application/pdf", b"%PDF-received"),
            ],
        )

    async def test_real_multipart_request_reaches_smtp(self):
        """라우터 테스트 클라이언트는 본문을 해석하지 않아, 실제 주소로 multipart를 한 번 보냅니다."""
        response = await self.async_client.post(
            "/api/v1/mail/send/files",
            data={
                "payload": json.dumps(self._payload()),
                "files": [
                    SimpleUploadedFile("견적서.pdf", b"%PDF-1", content_type="application/pdf"),
                    SimpleUploadedFile(
                        "b.bin", b"\x00\xff", content_type="application/octet-stream"
                    ),
                ],
            },
            headers=self._headers(),
        )
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(
            self._sent(),
            [
                ("견적서.pdf", "application/pdf", b"%PDF-1"),
                ("b.bin", "application/octet-stream", b"\x00\xff"),
            ],
        )

    async def test_upload_limits_and_bad_payload(self):
        good = json.dumps(self._payload())
        with patch("mail.attachments.MAX_TOTAL_BYTES", 4):
            too_big = await self._post_files(good, SimpleUploadedFile("a.bin", b"12345"))
        self.assertEqual(too_big.status_code, 400)
        with patch("mail.attachments.MAX_ATTACHMENTS", 1):
            too_many = await self._post_files(
                good, SimpleUploadedFile("a.bin", b"1"), SimpleUploadedFile("b.bin", b"1")
            )
        self.assertEqual(too_many.status_code, 400)
        for bad in ("{not json", '{"to": ["b@example.com"]}'):
            response = await self._post_files(bad, SimpleUploadedFile("a.bin", b"1"))
            self.assertEqual(response.status_code, 422, response.content)
        self.smtp.send_message.assert_not_called()

    async def _make_document(self, **kwargs) -> DocumentFile:
        return await sync_to_async(self._document)(**kwargs)
