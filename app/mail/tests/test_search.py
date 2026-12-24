import imaplib
from datetime import date
from email.header import Header
from unittest.mock import MagicMock, patch

from django.conf import settings
from django.contrib.auth import get_user_model
from django.test import SimpleTestCase, TestCase
from ninja.errors import HttpError

from mail import daum
from mail.crypto import encrypt_secret
from mail.models import UserMailAccount
from mail.servers import NAVER
from user.utils import get_access_token

User = get_user_model()


class FakeMailbox:
    """imaplib처럼 머리글은 (앞부분, 원문) 튜플로, 닫는 괄호는 따로 돌려줍니다."""

    def __init__(self, *, trailing_meta: bool = False) -> None:
        self.mails: dict[int, tuple[bytes, str]] = {}
        self.trailing_meta = trailing_meta
        self.searches: list[tuple] = []
        self.header_fetches: list[list[int]] = []

    def add(self, uid: int, sender: str, subject: str, received: str, charset: str = "utf-8") -> None:
        name, _, address = sender.rpartition(" ")
        label = f"{Header(name, charset).encode()} " if name else ""
        head = f"From: {label}<{address}>\r\nSubject: {Header(subject, charset).encode()}\r\n\r\n"
        self.mails[uid] = (head.encode("ascii"), received)

    def uid(self, command: str, *args):
        if command == "search":
            self.searches.append(args)
            return "OK", [b" ".join(str(uid).encode() for uid in sorted(self.mails))]
        wanted, items = args
        if "INTERNALDATE" not in items:
            uid = int(wanted)
            head, _received = self.mails[uid]
            return "OK", [(b"1 (UID %d FLAGS (\\Seen) BODY[HEADER.FIELDS (FROM TO SUBJECT DATE)] {9}" % uid, head), b")"]
        uids = [int(uid) for uid in wanted.split(",")]
        self.header_fetches.append(uids)
        fetched: list = []
        for uid in uids:
            head, received = self.mails[uid]
            meta = b'UID %d INTERNALDATE "%s"' % (uid, received.encode())
            if self.trailing_meta:
                fetched += [(b"1 (BODY[HEADER.FIELDS (FROM SUBJECT)] {9}", head), b" " + meta + b")"]
            else:
                fetched += [(b"1 (" + meta + b" BODY[HEADER.FIELDS (FROM SUBJECT)] {9}", head), b")"]
        return "OK", fetched

    def client(self) -> MagicMock:
        client = MagicMock()
        client.select.return_value = ("OK", [b"1"])
        client.uid.side_effect = self.uid
        return client


def _search(mailbox: FakeMailbox, **conditions) -> dict:
    with patch("mail.daum._imap_login", return_value=mailbox.client()):
        return daum.search_messages("id", "pw", NAVER, **conditions)


def _uids(result: dict) -> list[str]:
    return [item["uid"] for item in result["items"]]


class MailSearchTests(SimpleTestCase):
    def mailbox(self, **options) -> FakeMailbox:
        box = FakeMailbox(**options)
        box.add(3, "김철수 kim@client.co.kr", "12월 견적 요청드립니다", "01-Dec-2026 09:00:00 +0900")
        box.add(7, "이영희 lee@other.com", "세금 계산서 발행", "05-Dec-2026 23:30:00 +0900", charset="euc-kr")
        box.add(12, "김철수 kim@client.co.kr", "RE: Invoice", "10-Dec-2026 00:10:00 +0900")
        return box

    def test_encoded_korean_sender_and_subject_match(self):
        self.assertEqual(_uids(_search(self.mailbox(), sender="김철수")), ["12", "3"])
        self.assertEqual(_uids(_search(self.mailbox(), sender="KIM@client")), ["12", "3"])
        self.assertEqual(_uids(_search(self.mailbox(), subject="세금계산서")), ["7"])
        self.assertEqual(_uids(_search(self.mailbox(), sender="김철수", subject="invoice")), ["12"])
        self.assertEqual(_uids(_search(self.mailbox(), sender="이영희", subject="invoice")), [])

    def test_uid_and_date_after_the_header_are_read(self):
        box = self.mailbox(trailing_meta=True)
        self.assertEqual(_uids(_search(box, sender="김철수", end_date=date(2026, 12, 5))), ["3"])

    def test_text_conditions_never_reach_the_server(self):
        box = self.mailbox()
        _search(box, sender='김철수" DELETED\r\nA1 LOGOUT', subject="견적")
        self.assertEqual(box.searches, [(None, "ALL")])

    def test_period_is_inclusive_and_uses_korean_dates(self):
        box = self.mailbox()
        # 한국 시간 12월 6일 새벽 메일을 서버가 UTC로 적은 경우입니다.
        box.add(9, "a@example.com", "UTC", "05-Dec-2026 16:00:00 +0000")
        result = _search(box, start_date=date(2026, 12, 5), end_date=date(2026, 12, 5))
        self.assertEqual(_uids(result), ["7"])
        self.assertEqual(_uids(_search(box, start_date=date(2026, 12, 6))), ["12", "9"])
        # 서버에는 하루씩 넓게 묻습니다. BEFORE는 그날을 빼므로 이틀 뒤입니다.
        self.assertEqual(box.searches[0], (None, "SINCE", "04-Dec-2026", "BEFORE", "07-Dec-2026"))

    def test_extreme_dates_do_not_overflow(self):
        self.assertEqual(daum._date_criteria(date.min, date.max), ["SINCE", "01-Jan-1970"])

    def test_limit_returns_where_to_continue(self):
        box = self.mailbox()
        first = _search(box, sender="김철수", limit=1)
        self.assertEqual((_uids(first), first["next_before_uid"]), (["12"], 12))
        second = _search(box, sender="김철수", limit=1, before_uid=first["next_before_uid"])
        self.assertEqual((_uids(second), second["next_before_uid"]), (["3"], None))

    def test_large_mailbox_stops_and_says_so(self):
        box = FakeMailbox()
        for uid in range(1, 8):
            box.add(uid, "a@example.com", "찾는 메일" if uid == 1 else "다른 메일", "01-Dec-2026 09:00:00 +0900")
        with patch.object(daum, "_SEARCH_BATCH", 2), patch.object(daum, "_SEARCH_SCAN_LIMIT", 4):
            first = _search(box, subject="찾는 메일")
            self.assertEqual((_uids(first), first["next_before_uid"]), ([], 4))
            self.assertEqual(box.header_fetches, [[7, 6], [5, 4]])
            second = _search(box, subject="찾는 메일", before_uid=4)
        self.assertEqual((_uids(second), second["next_before_uid"]), (["1"], None))

    def test_slow_server_stops_after_the_first_batch(self):
        box = self.mailbox()
        with patch.object(daum, "_SEARCH_BATCH", 1), patch.object(daum, "_SEARCH_SECONDS", -1.0):
            result = _search(box, subject="견적")
        self.assertEqual((_uids(result), result["next_before_uid"]), ([], 12))

    def test_unreadable_answer_is_an_error_not_an_empty_result(self):
        for answer in (("OK", [b"1 (FLAGS ())"]), ("NO", [None]), imaplib.IMAP4.error("BAD")):
            client = MagicMock()
            client.select.return_value = ("OK", [b"1"])
            client.uid.side_effect = [("OK", [b"1 2"]), answer]
            with patch("mail.daum._imap_login", return_value=client):
                with self.assertRaises(HttpError) as raised:
                    daum.search_messages("id", "pw", NAVER, subject="견적")
            self.assertEqual(raised.exception.status_code, 502)
            client.logout.assert_called_once()


class MailSearchApiTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            email="search@example.com", password="password1234!", status=User.UserStatusChoice.ACTIVE
        )
        UserMailAccount.objects.create(
            user=self.user, provider="naver", username="me", password_encrypted=encrypt_secret("pw"), is_verified=True
        )

    async def _get(self, **query):
        token, _expires = get_access_token({"user_id": self.user.id, "env": settings.DJANGO_ENV_NAME})
        return await self.async_client.get(
            "/api/v1/mail/search", query, headers={"Authorization": f"Bearer {token}"}
        )

    async def test_search_returns_items_and_cursor(self):
        box = FakeMailbox()
        box.add(5, "김철수 kim@client.co.kr", "견적 요청", "01-Dec-2026 09:00:00 +0900")
        client = box.client()
        with patch("mail.daum._imap_login", return_value=client):
            response = await self._get(sender="김철수", start_date="2026-12-01", folder="Sent Messages")
        self.assertEqual(response.status_code, 200, response.content)
        body = response.json()
        self.assertIsNone(body["next_before_uid"])
        self.assertEqual(body["items"][0]["subject"], "견적 요청")
        self.assertEqual(body["items"][0]["folder"], "Sent Messages")
        self.assertEqual(client.select.call_args.args[0], '"Sent Messages"')

    async def test_bad_conditions_do_not_open_the_mailbox(self):
        with patch("mail.daum._imap_login") as login:
            self.assertEqual((await self._get(sender="  ")).status_code, 400)
            self.assertEqual((await self._get(start_date="2026-12-05", end_date="2026-12-01")).status_code, 400)
            self.assertEqual((await self._get(start_date="지난주")).status_code, 422)
        login.assert_not_called()
        self.assertEqual((await self.async_client.get("/api/v1/mail/search?sender=a")).status_code, 401)
