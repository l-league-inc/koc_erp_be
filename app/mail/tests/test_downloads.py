from email.message import EmailMessage
from unittest.mock import MagicMock, patch
from urllib.parse import quote, urlsplit

from asgiref.sync import sync_to_async
from django.conf import settings
from django.contrib.auth import get_user_model
from django.core import signing
from django.test import SimpleTestCase, TestCase

from mail import downloads
from mail.crypto import encrypt_secret
from mail.models import UserMailAccount
from user.utils import get_access_token

User = get_user_model()
_PDF = b"%PDF-1.4 quote"


def _mail() -> bytes:
    message = EmailMessage()
    message["Subject"] = "견적"
    message["From"] = "client@example.com"
    message.set_content("본문")
    message.add_attachment(_PDF, maintype="application", subtype="pdf", filename="견적 요청서.pdf")
    message.add_attachment("<script>alert(1)</script>", subtype="html", filename="a.html")
    return message.as_bytes()


class SaveNameTests(SimpleTestCase):
    def test_sender_cannot_break_the_save_command_or_the_extension(self):
        self.assertEqual(downloads._save_name("견적 요청서 (최종).pdf"), "견적 요청서 (최종).pdf")
        self.assertEqual(downloads._save_name("a'; rm -rf ~ #.pdf"), "a_; rm -rf ~ #.pdf")
        self.assertEqual(downloads._save_name('a’$(id)`id`".pdf'), "a__(id)_id__.pdf")
        self.assertEqual(downloads._save_name("../../.bashrc"), "bashrc")
        self.assertEqual(downloads._save_name("invoice\u202efdp.exe"), "invoice_fdp.exe")
        self.assertEqual(downloads._save_name("..."), "attachment")


class AttachmentLinkTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            email="reader@example.com", password="password1234!", status=User.UserStatusChoice.ACTIVE
        )
        UserMailAccount.objects.create(
            user=self.user, provider="naver", username="me", password_encrypted=encrypt_secret("pw"), is_verified=True
        )
        raw = _mail()
        self.imap = MagicMock()
        self.imap.select.return_value = ("OK", [b"1"])
        self.imap.uid.return_value = ("OK", [(b"1 (UID 7 FLAGS () BODY[] {%d}" % len(raw), raw), b")"])
        patcher = patch("mail.daum._imap_login", return_value=self.imap)
        patcher.start()
        self.addCleanup(patcher.stop)

    async def _link(self, part_id: str = "2", folder: str = "INBOX"):
        token, _expires = get_access_token({"user_id": self.user.id, "env": settings.DJANGO_ENV_NAME})
        return await self.async_client.post(
            f"/api/v1/mail/messages/7/attachments/{part_id}/link?folder={quote(folder)}",
            headers={"Authorization": f"Bearer {token}"},
        )

    async def test_link_downloads_the_original_file_without_login(self):
        response = await self._link(folder="보낸 메일")
        self.assertEqual(response.status_code, 200, response.content)
        link = response.json()
        self.assertEqual(
            (link["filename"], link["content_type"], link["size"], link["expires_in"]),
            ("견적 요청서.pdf", "application/pdf", len(_PDF), 1800),
        )
        self.assertNotIn(":", urlsplit(link["url"]).path)

        self.imap.select.reset_mock()
        opened = await self.async_client.get(f"{urlsplit(link['url']).path}?utm_source=chatgpt.com")
        self.assertEqual(opened.status_code, 200)
        self.assertEqual(opened.content, _PDF)
        self.assertEqual(opened["Content-Type"], "application/pdf")
        self.assertIn(f"filename*=UTF-8''{quote('견적 요청서.pdf')}", opened["Content-Disposition"])
        self.assertEqual(opened["Cache-Control"], "no-store")
        # 링크를 만든 폴더에서 다시 가져옵니다.
        self.assertEqual(self.imap.select.call_args.args[0], '"&vPSwuA- &ulTHfA-"')

    async def test_html_attachment_never_opens_as_a_page(self):
        link = (await self._link("3")).json()
        opened = await self.async_client.get(urlsplit(link["url"]).path)
        self.assertTrue(opened["Content-Disposition"].startswith("attachment;"))
        self.assertEqual(opened["X-Content-Type-Options"], "nosniff")
        self.assertIn("sandbox", opened["Content-Security-Policy"])

    async def test_missing_part_gets_no_link(self):
        self.assertEqual((await self._link("9")).status_code, 404)
        self.assertEqual((await self._link("x")).status_code, 400)

    async def test_expired_changed_or_blocked_links_do_not_reach_the_mailbox(self):
        path = urlsplit((await self._link()).json()["url"]).path
        self.imap.reset_mock()
        with patch.object(downloads, "LINK_EXPIRES", -1):
            expired = await self.async_client.get(path)
        self.assertEqual(expired.status_code, 410)
        self.assertIn("만료", expired.content.decode())
        self.assertEqual((await self.async_client.get(path + "x")).status_code, 400)
        # 다른 링크의 서명은 쓸 수 없습니다.
        other = signing.dumps(
            {"user": self.user.id, "uid": "7", "part": "2", "folder": "INBOX"}, salt="mail.upload-link"
        ).replace(":", ".")
        self.assertEqual((await self.async_client.get(f"/media/mail-attachment/{other}")).status_code, 400)
        self.user.status = User.UserStatusChoice.SUSPENDED
        await sync_to_async(self.user.save)()
        self.assertEqual((await self.async_client.get(path)).status_code, 403)
        self.imap.uid.assert_not_called()
