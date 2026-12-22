import imaplib
import smtplib
from unittest.mock import MagicMock, patch

from django.test import SimpleTestCase
from ninja.errors import HttpError

from mail.daum import _smtp_login, get_message, list_messages, send_message
from mail.servers import DAUM, NAVER


class SmtpLoginTests(SimpleTestCase):
    def test_daum_uses_ssl(self):
        client = MagicMock()
        with patch("mail.daum.smtplib.SMTP_SSL", return_value=client) as ssl:
            logged = _smtp_login("user", "secret", DAUM)
        self.assertIs(logged, client)
        ssl.assert_called_once()
        self.assertEqual(ssl.call_args.args[:2], ("smtp.daum.net", 465))
        client.login.assert_called_once_with("user", "secret")

    def test_naver_uses_starttls_on_587(self):
        client = MagicMock()
        client.has_extn.return_value = True
        with (
            patch("mail.daum.smtplib.SMTP", return_value=client) as plain,
            patch("mail.daum.smtplib.SMTP_SSL") as ssl,
        ):
            logged = _smtp_login("user", "secret", NAVER)
        self.assertIs(logged, client)
        plain.assert_called_once()
        self.assertEqual(plain.call_args.args[:2], ("smtp.naver.com", 587))
        client.starttls.assert_called_once()
        client.login.assert_called_once_with("user", "secret")
        ssl.assert_not_called()

    def test_naver_falls_back_to_ssl_when_starttls_is_missing(self):
        plain = MagicMock()
        plain.has_extn.return_value = False
        ssl_client = MagicMock()
        with (
            patch("mail.daum.smtplib.SMTP", return_value=plain),
            patch("mail.daum.smtplib.SMTP_SSL", return_value=ssl_client) as ssl,
        ):
            logged = _smtp_login("user", "secret", NAVER)
        self.assertIs(logged, ssl_client)
        self.assertEqual(ssl.call_args.args[:2], ("smtp.naver.com", 465))
        ssl_client.login.assert_called_once_with("user", "secret")

    def test_naver_auth_failure_does_not_fall_back(self):
        plain = MagicMock()
        plain.has_extn.return_value = True
        plain.login.side_effect = smtplib.SMTPAuthenticationError(535, b"no")
        with (
            patch("mail.daum.smtplib.SMTP", return_value=plain),
            patch("mail.daum.smtplib.SMTP_SSL") as ssl,
        ):
            with self.assertRaises(HttpError):
                _smtp_login("user", "secret", NAVER)
        ssl.assert_not_called()

    def test_sender_domain_follows_provider(self):
        client = MagicMock()
        with (
            patch("mail.daum._smtp_login", return_value=client),
            patch("mail.daum._imap_login", side_effect=HttpError(502, "닫힘")),
        ):
            daum_sent = send_message(
                "daumid",
                "secret",
                DAUM,
                to=["a@example.com"],
                subject="안녕",
                body="본문",
            )
            naver_sent = send_message(
                "naverid",
                "secret",
                NAVER,
                to=["a@example.com"],
                subject="안녕",
                body="본문",
            )
        self.assertEqual(daum_sent["sender"], "daumid@daum.net")
        self.assertEqual(naver_sent["sender"], "naverid@naver.com")


class MailFolderTests(SimpleTestCase):
    def imap(self, **select) -> MagicMock:
        client = MagicMock()
        client.select.configure_mock(**(select or {"return_value": ("OK", [b"0"])}))
        client.uid.return_value = ("OK", [b""])
        client.list.return_value = ("OK", [b'(\\HasNoChildren) "/" "INBOX"'])
        return client

    def opened(self, folder: str) -> str:
        client = self.imap()
        with patch("mail.daum._imap_login", return_value=client):
            list_messages("user", "secret", DAUM, folder=folder)
        return client.select.call_args.args[0]

    def test_folder_name_is_quoted(self):
        self.assertEqual(self.opened("INBOX"), '"INBOX"')
        self.assertEqual(self.opened("Sent Messages"), '"Sent Messages"')
        self.assertEqual(self.opened('a"b\\c'), '"a\\"b\\\\c"')

    def test_korean_folder_name_uses_imap_utf7(self):
        # RFC 3501 5.1.3의 예시와 같은 변환입니다.
        self.assertEqual(self.opened("台北"), '"&U,BTFw-"')
        self.assertEqual(self.opened("보낸 메일&함"), '"&vPSwuA- &ulTHfA-&-&1Wg-"')
        self.assertEqual(self.opened("&U,BTFw-"), '"&U,BTFw-"')

    def test_control_characters_never_reach_the_server(self):
        client = self.imap()
        with patch("mail.daum._imap_login", return_value=client):
            with self.assertRaises(HttpError) as raised:
                list_messages("user", "secret", DAUM, folder="INBOX\r\nA1 DELETE INBOX")
        self.assertEqual(raised.exception.status_code, 400)
        client.select.assert_not_called()

    def test_rejected_folder_is_400_for_list_and_detail(self):
        error = imaplib.IMAP4.error("EXAMINE command error: BAD [b'EXAMINE failed. Illegal arguments.']")
        for select in ({"side_effect": error}, {"return_value": ("NO", [b"no such mailbox"])}):
            client = self.imap(**select)
            with patch("mail.daum._imap_login", return_value=client):
                for call in (
                    lambda: list_messages("user", "secret", DAUM, folder="없는 폴더"),
                    lambda: get_message("user", "secret", "7", DAUM, folder="없는 폴더"),
                ):
                    with self.assertRaises(HttpError) as raised:
                        call()
                    self.assertEqual(raised.exception.status_code, 400)
            self.assertEqual(client.logout.call_count, 2)

    def test_dropped_connection_is_502(self):
        client = self.imap(side_effect=imaplib.IMAP4.abort("socket error: EOF"))
        with patch("mail.daum._imap_login", return_value=client):
            with self.assertRaises(HttpError) as raised:
                list_messages("user", "secret", DAUM)
        self.assertEqual(raised.exception.status_code, 502)
