from email.message import EmailMessage
from unittest.mock import MagicMock, patch

from django.test import SimpleTestCase
from ninja.errors import HttpError

from mail import daum
from mail.servers import DAUM


def _raw_message() -> bytes:
    message = EmailMessage()
    message["Subject"] = "견적 회신"
    message["From"] = "a@example.com"
    message["To"] = "b@example.com"
    message.set_content("평문 본문입니다.\n둘째 줄", charset="utf-8", cte="base64")
    message.add_alternative(
        '<p style="color:red">안녕하세요 &amp; 반갑습니다</p><img src="cid:logo@koc">',
        subtype="html",
        charset="euc-kr",
        cte="quoted-printable",
    )
    html_part = message.get_payload()[1]
    html_part.add_related(
        b"\x89PNG-bytes",
        maintype="image",
        subtype="png",
        cid="<logo@koc>",
        disposition="inline",
    )
    message.add_attachment(
        "a,b\n1,2\n".encode("utf-8"),
        maintype="text",
        subtype="csv",
        filename="견적 목록.csv",
    )
    message.add_attachment(
        b"%PDF-1.4",
        maintype="application",
        subtype="pdf",
        filename="report.pdf",
    )
    return message.as_bytes()


def _client(raw: bytes) -> MagicMock:
    client = MagicMock()
    client.select.return_value = ("OK", [b"1"])
    client.uid.return_value = (
        "OK",
        [(b"1 (UID 7 FLAGS (\\Seen) BODY[] {%d}" % len(raw), raw), b")"],
    )
    return client


class MailParserTests(SimpleTestCase):
    def test_detail_keeps_raw_html_text_and_lists_attachments(self):
        raw = _raw_message()
        with patch("mail.daum._imap_login", return_value=_client(raw)):
            detail = daum.get_message("id", "pw", "7", DAUM)

        self.assertEqual(detail["text"], "평문 본문입니다.\n둘째 줄\n")
        self.assertIn('<p style="color:red">안녕하세요 &amp; 반갑습니다</p>', detail["html"])
        self.assertIn('src="cid:logo@koc"', detail["html"])
        self.assertTrue(detail["body"].startswith("평문 본문입니다."))
        self.assertEqual(detail["flags"], ["seen"])

        attachments = {item["filename"]: item for item in detail["attachments"]}
        self.assertEqual(set(attachments), {"part-1.2.2.png", "견적 목록.csv", "report.pdf"})
        logo = attachments["part-1.2.2.png"]
        self.assertEqual(logo["part_id"], "1.2.2")
        self.assertTrue(logo["inline"])
        self.assertEqual(logo["content_id"], "logo@koc")
        self.assertEqual(logo["size"], len(b"\x89PNG-bytes"))
        csv = attachments["견적 목록.csv"]
        self.assertEqual(csv["part_id"], "2")
        self.assertFalse(csv["inline"])
        self.assertIsNone(csv["content_id"])
        self.assertEqual(csv["content_type"], "text/csv")

    def test_attachment_returns_original_bytes(self):
        raw = _raw_message()
        with patch("mail.daum._imap_login", return_value=_client(raw)):
            filename, content_type, payload = daum.get_attachment("id", "pw", "7", "3", DAUM)
        self.assertEqual(filename, "report.pdf")
        self.assertEqual(content_type, "application/pdf")
        self.assertEqual(payload, b"%PDF-1.4")

        with patch("mail.daum._imap_login", return_value=_client(raw)):
            _, image_type, image = daum.get_attachment("id", "pw", "7", "1.2.2", DAUM)
        self.assertEqual(image_type, "image/png")
        self.assertEqual(image, b"\x89PNG-bytes")

    def test_attachment_rejects_bad_or_missing_part(self):
        raw = _raw_message()
        with self.assertRaises(HttpError) as caught:
            daum.get_attachment("id", "pw", "7", "../1", DAUM)
        self.assertEqual(caught.exception.status_code, 400)
        with patch("mail.daum._imap_login", return_value=_client(raw)):
            with self.assertRaises(HttpError) as caught:
                daum.get_attachment("id", "pw", "7", "9", DAUM)
        self.assertEqual(caught.exception.status_code, 404)

    def test_euc_kr_label_reads_cp949_extended_hangul(self):
        message = EmailMessage()
        message["Subject"] = "x"
        message.set_content("똠방각하 뷁".encode("cp949"), maintype="text", subtype="plain")
        message.replace_header("Content-Type", 'text/plain; charset="euc-kr"')
        with patch("mail.daum._imap_login", return_value=_client(message.as_bytes())):
            detail = daum.get_message("id", "pw", "7", DAUM)
        self.assertEqual(detail["text"].strip(), "똠방각하 뷁")
        self.assertEqual(detail["html"], "")
        self.assertEqual(detail["attachments"], [])
