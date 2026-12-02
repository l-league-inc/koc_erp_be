from django.contrib.auth import get_user_model
from django.test import TestCase
from ninja.errors import HttpError

from notification.models import Notification
from workspace.models import Database, Record, RecordActivity, Workspace, WorkspaceMember
from workspace.pages import seed_koc_pages
from workspace.utils import create_record, delete_record, duplicate_record, export_values, update_record

User = get_user_model()
USER = RecordActivity.Source.USER


class ApprovalGuardTests(TestCase):
    def setUp(self):
        self.owner = User.objects.create_user(
            email="ceo@example.com",
            password="password1234!",
            status=User.UserStatusChoice.ACTIVE,
            name="김대표",
        )
        self.member = User.objects.create_user(
            email="member@example.com",
            password="password1234!",
            status=User.UserStatusChoice.ACTIVE,
            name="이멤버",
        )
        self.other = User.objects.create_user(
            email="other@example.com",
            password="password1234!",
            status=User.UserStatusChoice.ACTIVE,
            name="박동료",
        )
        seed_koc_pages()
        self.workspace = Workspace.objects.get(slug="koc")
        self.assertEqual(
            WorkspaceMember.objects.get(workspace=self.workspace, user=self.member).role,
            WorkspaceMember.Role.MEMBER,
        )
        employees = self.db("employees")
        self.owner_row = self._employee(employees, "김대표", self.owner.email)
        self.member_row = self._employee(employees, "이멤버", self.member.email)
        self.other_row = self._employee(employees, "박동료", self.other.email)

    def db(self, slug: str) -> Database:
        return Database.objects.get(workspace=self.workspace, slug=slug)

    def _employee(self, employees: Database, title: str, email: str) -> int:
        saved = create_record(
            self.owner,
            employees.id,
            {"title": title, "values": {"email": email, "employment_status": "재직"}},
            USER,
        )
        return saved["id"]

    def _submit(self, user, slug: str = "expense_request", **values) -> dict:
        return create_record(
            user,
            self.db(slug).id,
            {"title": "택시비", "values": {"amount": 15000, **values}},
            USER,
        )

    def _values(self, record_id: int) -> dict:
        return export_values(Record.objects.get(id=record_id))

    def test_member_submission_is_waiting_and_owned_by_member(self):
        for slug in ("expense_request", "purchase_request"):
            saved = self._submit(self.member, slug)
            values = self._values(saved["id"])
            self.assertEqual(values["approval_status"], "대기")
            self.assertEqual([card["id"] for card in values["employee"]], [self.member_row])
        self.assertTrue(
            Notification.objects.filter(user=self.owner, metadata__kind="approval").exists()
        )

    def test_member_cannot_approve_or_pick_approver_or_file_for_others(self):
        with self.assertRaises(HttpError) as approved:
            self._submit(self.member, approval_status="승인")
        self.assertEqual(approved.exception.status_code, 403)
        with self.assertRaises(HttpError) as approver:
            self._submit(self.member, approver=[self.owner_row])
        self.assertEqual(approver.exception.status_code, 403)
        with self.assertRaises(HttpError) as other:
            self._submit(self.member, employee=[self.other_row])
        self.assertEqual(other.exception.status_code, 403)

        saved = self._submit(self.member)
        with self.assertRaises(HttpError):
            update_record(self.member, saved["id"], {"values": {"approval_status": "승인"}}, USER)
        with self.assertRaises(HttpError):
            update_record(self.other, saved["id"], {"values": {"amount": 1}}, USER)

    def test_manager_approves_and_member_can_no_longer_edit_or_delete(self):
        saved = self._submit(self.member)
        update_record(self.owner, saved["id"], {"values": {"approval_status": "승인"}}, USER)
        values = self._values(saved["id"])
        self.assertEqual(values["approval_status"], "승인")
        self.assertEqual([card["id"] for card in values["approver"]], [self.owner_row])
        self.assertTrue(
            Notification.objects.filter(user=self.member, metadata__kind="approval_decision").exists()
        )

        with self.assertRaises(HttpError) as edit:
            update_record(self.member, saved["id"], {"values": {"amount": 1}}, USER)
        self.assertEqual(edit.exception.status_code, 403)
        with self.assertRaises(HttpError) as delete:
            delete_record(self.member, saved["id"])
        self.assertEqual(delete.exception.status_code, 403)

    def test_rejected_request_goes_back_to_waiting_when_member_edits(self):
        saved = self._submit(self.member)
        update_record(self.owner, saved["id"], {"values": {"approval_status": "반려"}}, USER)
        update_record(self.member, saved["id"], {"values": {"amount": 12000}}, USER)
        self.assertEqual(self._values(saved["id"])["approval_status"], "대기")

    def test_member_cannot_delete_another_members_request(self):
        saved = self._submit(self.member)
        with self.assertRaises(HttpError) as other:
            delete_record(self.other, saved["id"])
        self.assertEqual(other.exception.status_code, 403)
        delete_record(self.member, saved["id"])
        self.assertFalse(Record.objects.filter(id=saved["id"]).exists())

    def test_manager_filing_without_status_defaults_to_waiting(self):
        saved = self._submit(self.owner, employee=[self.member_row])
        values = self._values(saved["id"])
        self.assertEqual(values["approval_status"], "대기")
        self.assertEqual([card["id"] for card in values["employee"]], [self.member_row])

    def test_duplicate_drops_approval(self):
        saved = self._submit(self.member)
        update_record(self.owner, saved["id"], {"values": {"approval_status": "승인"}}, USER)
        copy = duplicate_record(self.owner, saved["id"], USER)
        values = self._values(copy["id"])
        self.assertEqual(values["approval_status"], "대기")
        self.assertFalse(values.get("approver"))
