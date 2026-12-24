import email
import smtplib
from email import policy
from email.message import EmailMessage
from unittest.mock import MagicMock, patch

from asgiref.sync import sync_to_async
from django.conf import settings
from django.contrib.auth import get_user_model
from django.db import DatabaseError
from django.test import SimpleTestCase, TestCase
from django.urls import reverse
from ninja.errors import HttpError

from mail import representative, service
from mail.admin import RepresentativeMailAccountForm
from mail.crypto import decrypt_secret, encrypt_secret
from mail.models import RepresentativeMailAccount, RepresentativeMailLog, UserMailAccount
from mail.servers import DAUM, assert_public_host, custom_server
from user.utils import get_access_token
from workspace.models import Workspace, WorkspaceMember

User = get_user_model()
Role = WorkspaceMember.Role
ADDRESS = "ceo@company.example"


def _resolve(*addresses: str):
    return patch("mail.servers.socket.getaddrinfo", return_value=[(0, 0, 0, "", (item, 0)) for item in addresses])


class ServerAddressTests(SimpleTestCase):
    def test_internal_addresses_are_refused(self):
        for host in ("127.0.0.1", "169.254.169.254", "localhost", "redis", "", "a b.com", "smtp.example.com\r\nX"):
            with _resolve("8.8.8.8") as lookup, self.assertRaises(HttpError) as raised:
                assert_public_host(host)
            self.assertEqual(raised.exception.status_code, 400, host)
            lookup.assert_not_called()
        # 이름은 멀쩡해도 내부망을 가리키면 막습니다.
        for address in ("10.0.0.5", "127.0.0.1", "169.254.169.254", "fd12::1", "::ffff:10.0.0.5"):
            with _resolve("8.8.8.8", address), self.assertRaises(HttpError):
                assert_public_host("smtp.example.com")
        with _resolve("8.8.8.8", "2001:4860:4860::8888"):
            assert_public_host("smtp.example.com")

    def test_unknown_host_is_a_clear_error(self):
        with patch("mail.servers.socket.getaddrinfo", side_effect=OSError("not known")):
            with self.assertRaises(HttpError) as raised:
                assert_public_host("smtp.example.com")
        self.assertIn("찾을 수 없습니다", raised.exception.message)

    def test_port_decides_encryption(self):
        with _resolve("8.8.8.8"):
            self.assertEqual(custom_server("smtp.a.com", 465, "imap.a.com", "a.com").smtp_mode, "ssl")
            self.assertEqual(custom_server("smtp.a.com", 587, "imap.a.com", "a.com").smtp_mode, "starttls")
            with self.assertRaises(HttpError):
                custom_server("smtp.a.com", 25, "imap.a.com", "a.com")


class RepresentativeFixture(TestCase):
    def setUp(self):
        self.workspace = Workspace.objects.create(name="회사", slug="company")
        self.owner = self._user("owner@example.com", Role.OWNER)
        self.manager = self._user("manager@example.com", Role.ADMIN)
        self.delegate = self._user("delegate@example.com", Role.MEMBER)
        self.member = self._user("member@example.com", Role.MEMBER)
        self.outsider = self._user("outsider@example.com", None)
        self.imap = MagicMock()
        self.imap.list.return_value = ("OK", [b'(\\HasNoChildren \\Sent) "/" "Sent"'])
        self.imap.select.return_value = ("OK", [b"1"])
        self.imap.uid.return_value = ("OK", [b""])
        self.imap.append.return_value = ("OK", [b""])
        self.smtp = MagicMock()
        self._start(patch("mail.daum._imap_login", return_value=self.imap))
        self.smtp_login = self._start(patch("mail.daum._smtp_login", return_value=self.smtp))
        self._start(_resolve("8.8.8.8"))

    def _start(self, patcher) -> MagicMock:
        self.addCleanup(patcher.stop)
        return patcher.start()

    def _user(self, address: str, role: str | None):
        user = User.objects.create_user(
            email=address, name=address.split("@")[0], password="password1234!", status=User.UserStatusChoice.ACTIVE
        )
        if role:
            WorkspaceMember.objects.create(workspace=self.workspace, user=user, role=role)
        return user

    def _account(self, workspace: Workspace | None = None) -> RepresentativeMailAccount:
        account = RepresentativeMailAccount.objects.create(
            workspace=workspace or self.workspace,
            address=ADDRESS,
            sender_name="박대표, KOC",
            username="login-id",
            password_encrypted=encrypt_secret("company-pw"),
            smtp_host="smtp.company.example",
            smtp_port=587,
            imap_host="imap.company.example",
            is_verified=True,
        )
        account.senders.add(self.delegate)
        return account

    def _own_mailbox(self, user) -> None:
        UserMailAccount.objects.create(
            user=user, provider="naver", username="own", password_encrypted=encrypt_secret("own-pw"), is_verified=True
        )

    async def _call(self, method: str, path: str, user, data=None):
        token, _expires = get_access_token({"user_id": user.id, "env": settings.DJANGO_ENV_NAME})
        extra = {} if data is None else {"data": data, "content_type": "application/json"}
        return await getattr(self.async_client, method)(
            f"/api/v1/mail{path}", headers={"Authorization": f"Bearer {token}"}, **extra
        )

    async def _send(self, user, **extra):
        return await self._call(
            "post", "/send", user, {"to": ["client@example.com"], "subject": "제출", "body": "첨부드립니다.", **extra}
        )

    def _sent(self) -> EmailMessage:
        self.smtp.send_message.assert_called_once()
        raw = self.smtp.send_message.call_args.args[0].as_bytes()
        return email.message_from_bytes(raw, policy=policy.default)


class RepresentativeSettingTests(RepresentativeFixture):
    def _body(self, **extra) -> dict:
        return {
            "address": ADDRESS,
            "sender_name": "박대표",
            "app_password": "company-pw",
            "smtp_host": "SMTP.company.example",
            "smtp_port": 465,
            "imap_host": "imap.company.example",
            "sender_ids": [self.delegate.id],
            **extra,
        }

    async def _save(self, user=None, **extra):
        return await self._call(
            "put", f"/representative?workspace_id={self.workspace.id}", user or self.owner, self._body(**extra)
        )

    async def _load(self, user=None):
        return await self._call("get", f"/representative?workspace_id={self.workspace.id}", user or self.owner)

    async def test_manager_registers_a_domain_account(self):
        self.assertIsNone((await self._load()).json())
        saved = await self._save(self.manager)
        self.assertEqual(saved.status_code, 200, saved.content)
        body = saved.json()
        self.assertEqual((body["address"], body["username"], body["smtp_host"]), (ADDRESS, ADDRESS, "smtp.company.example"))
        self.assertTrue(body["is_verified"])
        self.assertEqual([row["email"] for row in body["senders"]], ["delegate@example.com"])
        self.assertNotIn("password", saved.content.decode())
        username, password, server = self.smtp_login.call_args.args
        self.assertEqual((username, password), (ADDRESS, "company-pw"))
        self.assertEqual((server.smtp_host, server.smtp_mode, server.imap_host), ("smtp.company.example", "ssl", "imap.company.example"))
        stored = await RepresentativeMailAccount.objects.aget()
        self.assertEqual(decrypt_secret(stored.password_encrypted), "company-pw")

    async def test_only_managers_can_see_or_change_it(self):
        await sync_to_async(self._account)()
        for user in (self.delegate, self.member, self.outsider):
            self.assertEqual((await self._load(user)).status_code, 403)
            self.assertEqual((await self._save(user)).status_code, 403)
            removed = await self._call("delete", f"/representative?workspace_id={self.workspace.id}", user)
            self.assertEqual(removed.status_code, 403)

    async def test_failed_check_names_the_server_and_keeps_the_old_setting(self):
        await sync_to_async(self._account)()
        self.smtp_login.side_effect = HttpError(400, "메일 서버 로그인이 실패했습니다.")
        failed = await self._save(app_password="wrong", address="other@company.example")
        self.assertEqual(failed.status_code, 400)
        self.assertIn("보내는 서버(SMTP)", failed.json()["detail"])
        stored = await RepresentativeMailAccount.objects.aget()
        self.assertEqual((stored.address, decrypt_secret(stored.password_encrypted)), (ADDRESS, "company-pw"))
        self.assertTrue(stored.is_verified)

    async def test_stored_password_never_goes_to_a_new_server(self):
        await sync_to_async(self._account)()
        same = {"username": "login-id", "smtp_host": "smtp.company.example", "smtp_port": 587, "app_password": ""}
        kept = await self._save(**same, sender_name="새 이름", sender_ids=None)
        self.assertEqual(kept.status_code, 200, kept.content)
        self.assertEqual(kept.json()["sender_name"], "새 이름")
        self.assertEqual(len(kept.json()["senders"]), 1)
        moved = await self._save(**{**same, "smtp_host": "smtp.attacker.example"})
        self.assertEqual(moved.status_code, 400)
        self.assertIn("다시 입력", moved.json()["detail"])
        self.smtp_login.assert_not_called()

    async def test_bad_values(self):
        self.assertEqual((await self._save(address="대표")).status_code, 400)
        self.assertEqual((await self._save(app_password="")).status_code, 400)
        self.assertEqual((await self._save(imap_host="")).status_code, 400)
        self.assertEqual((await self._save(smtp_port=25)).status_code, 422)
        self.assertEqual((await self._save(sender_ids=[self.outsider.id])).status_code, 400)
        self.assertFalse(await RepresentativeMailAccount.objects.aexists())

    async def test_daum_account_needs_no_host(self):
        saved = await self._save(provider="daum", smtp_host="", imap_host="")
        self.assertEqual(saved.status_code, 200, saved.content)
        self.assertIs(self.smtp_login.call_args.args[2], DAUM)

    async def test_delete_forgets_the_password_and_allows_registering_again(self):
        account = await sync_to_async(self._account)()
        await self._send(self.delegate, send_as="representative")
        removed = await self._call("delete", f"/representative?workspace_id={self.workspace.id}", self.owner)
        self.assertEqual(removed.status_code, 204)
        stored = await RepresentativeMailAccount.all_objects.aget(id=account.id)
        self.assertEqual(stored.password_encrypted, "")
        self.assertEqual(await RepresentativeMailLog.objects.acount(), 1)
        self.assertEqual((await self._send(self.owner, send_as="representative")).status_code, 400)
        self.assertEqual((await self._save()).status_code, 200)


class RepresentativeSendTests(RepresentativeFixture):
    async def test_delegate_without_own_account_sends_as_the_company(self):
        await sync_to_async(self._account)()
        response = await self._send(self.delegate, send_as="representative", bcc=["hidden@example.com"])
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json()["sender"], ADDRESS)
        self.assertTrue(response.json()["saved_to_sent"])
        sender = self._sent()["From"].addresses[0]
        self.assertEqual((sender.display_name, sender.addr_spec), ("박대표, KOC", ADDRESS))
        self.assertEqual(self.smtp.send_message.call_args.kwargs["from_addr"], ADDRESS)
        self.assertEqual(self.smtp_login.call_args.args[:2], ("login-id", "company-pw"))
        log = await RepresentativeMailLog.objects.select_related("user").aget()
        self.assertEqual((log.user, log.status, log.address), (self.delegate, "sent", ADDRESS))
        self.assertEqual((log.to, log.bcc, log.subject), (["client@example.com"], ["hidden@example.com"], "제출"))

    async def test_only_managers_and_chosen_members_can_send(self):
        await sync_to_async(self._account)()
        await sync_to_async(self._own_mailbox)(self.member)
        for user in (self.member, self.outsider):
            refused = await self._send(user, send_as="representative", workspace_id=self.workspace.id)
            self.assertEqual(refused.status_code, 403, refused.content)
        self.assertEqual((await self._send(self.member, send_as="representative")).status_code, 403)
        # 권한을 받았어도 워크스페이스에서 나가면 보낼 수 없습니다.
        await WorkspaceMember.objects.filter(user=self.delegate).adelete()
        self.assertEqual((await self._send(self.delegate, send_as="representative")).status_code, 400)
        self.smtp.send_message.assert_not_called()
        self.assertEqual((await self._send(self.manager, send_as="representative")).status_code, 200)

    async def test_default_is_still_the_own_account(self):
        await sync_to_async(self._account)()
        self.assertEqual((await self._send(self.delegate)).status_code, 400)
        await sync_to_async(self._own_mailbox)(self.delegate)
        response = await self._send(self.delegate)
        self.assertEqual(response.json()["sender"], "own@naver.com")
        self.assertFalse(await RepresentativeMailLog.objects.aexists())

    async def test_failure_is_logged_with_the_reason(self):
        await sync_to_async(self._account)()
        self.smtp.send_message.side_effect = smtplib.SMTPServerDisconnected("closed")
        self.assertEqual((await self._send(self.delegate, send_as="representative")).status_code, 502)
        log = await RepresentativeMailLog.objects.aget()
        self.assertEqual((log.status, log.error), ("failed", "메일 발송에 실패했습니다."))

    async def test_reply_and_received_attachment_come_from_the_own_mailbox(self):
        await sync_to_async(self._account)()
        ref = {"attachments": [{"source": "mail", "uid": "7", "part_id": "2"}]}
        refused = await self._send(self.delegate, send_as="representative", **ref)
        self.assertEqual(refused.status_code, 400)
        await sync_to_async(self._own_mailbox)(self.delegate)
        with (
            patch("mail.daum.get_attachments", return_value=[("계획서.hwp", "application/x-hwp", b"hwp")]) as files,
            patch("mail.daum.get_thread_headers", return_value={"In-Reply-To": "<a@b>", "References": "<a@b>"}) as thread,
        ):
            response = await self._send(self.delegate, send_as="representative", in_reply_to={"uid": "7"}, **ref)
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(files.call_args.args[:2], ("own", "own-pw"))
        self.assertEqual(thread.call_args.args[:2], ("own", "own-pw"))
        sent = self._sent()
        self.assertEqual((sent["In-Reply-To"], sent["From"].addresses[0].addr_spec), ("<a@b>", ADDRESS))
        self.assertEqual((await RepresentativeMailLog.objects.aget()).attachments, ["계획서.hwp"])

    async def test_account_lists_only_usable_company_accounts(self):
        await sync_to_async(self._account)()
        expected = {
            "workspace_id": self.workspace.id,
            "workspace_name": "회사",
            "address": ADDRESS,
            "sender_name": "박대표, KOC",
        }
        for user, rows in ((self.owner, [expected]), (self.delegate, [expected]), (self.member, []), (self.outsider, [])):
            response = await self._call("get", "/account", user)
            self.assertEqual(response.json()["representatives"], rows, user.email)

    def test_several_companies_need_a_workspace(self):
        other = Workspace.objects.create(name="다른 회사", slug="other")
        WorkspaceMember.objects.create(workspace=other, user=self.owner, role=Role.OWNER)
        self._account()
        self._account(other)
        with self.assertRaises(HttpError) as raised:
            representative.sendable_account(self.owner, None)
        self.assertEqual(raised.exception.status_code, 400)
        self.assertEqual(representative.sendable_account(self.owner, other.id).workspace_id, other.id)

    def test_log_failure_does_not_fail_a_sent_mail(self):
        self._account()
        with patch.object(RepresentativeMailLog.objects, "create", side_effect=DatabaseError("down")):
            sent = service.send_message(
                self.owner, to=["a@example.com"], subject="s", body="b", send_as="representative"
            )
        self.assertEqual(sent["sender"], ADDRESS)


class RepresentativeAdminTests(RepresentativeFixture):
    def _data(self, **extra) -> dict:
        return {
            "workspace": self.workspace.id,
            "provider": "custom",
            "address": ADDRESS,
            "sender_name": "",
            "username": "login-id",
            "app_password": "company-pw",
            "smtp_host": "smtp.company.example",
            "smtp_port": 587,
            "imap_host": "imap.company.example",
            "senders": [self.delegate.id],
            **extra,
        }

    def test_form_encrypts_and_guards_the_password(self):
        form = RepresentativeMailAccountForm(data=self._data())
        self.assertTrue(form.is_valid(), form.errors)
        account = form.save()
        self.assertEqual(decrypt_secret(account.password_encrypted), "company-pw")
        self.assertEqual(list(account.senders.all()), [self.delegate])
        renamed = RepresentativeMailAccountForm(data=self._data(app_password="", sender_name="KOC"), instance=account)
        self.assertTrue(renamed.is_valid(), renamed.errors)
        account.refresh_from_db()
        moved = RepresentativeMailAccountForm(data=self._data(app_password="", smtp_host="smtp.x.example"), instance=account)
        self.assertIn("app_password", moved.errors)
        self.assertIn("smtp_host", RepresentativeMailAccountForm(data=self._data(smtp_host="")).errors)

    def test_pages_open_and_logs_are_read_only(self):
        account = self._account()
        service.send_message(self.delegate, to=["a@example.com"], subject="제출", body="b", send_as="representative")
        staff = User.objects.create_superuser(email="root@example.com", password="password1234!")
        self.client.force_login(staff)
        change = self.client.get(reverse("admin:mail_representativemailaccount_change", args=[account.id]))
        self.assertEqual(change.status_code, 200)
        self.assertNotContains(change, account.password_encrypted)
        logs = self.client.get(reverse("admin:mail_representativemaillog_changelist"))
        self.assertContains(logs, "제출")
        self.assertEqual(self.client.get(reverse("admin:mail_representativemaillog_add")).status_code, 403)
        checked = self.client.post(
            reverse("admin:mail_representativemailaccount_changelist"),
            {"action": "verify_selected_representatives", "_selected_action": [account.id]},
            follow=True,
        )
        self.assertContains(checked, "1건 연결을 확인했습니다.")
