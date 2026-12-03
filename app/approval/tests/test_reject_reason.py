"""결재 반려 사유: 결정 API로 남기고, 승인하면 비우고, 멤버는 못 고칩니다."""

from datetime import date

from ninja.errors import HttpError

from approval.service import decide
from approval.tests.test_api import MCP, USER, ApprovalFixture
from notification.models import Notification
from workspace.models import Record
from workspace.utils import duplicate_record, export_values, update_record


class RejectReasonTests(ApprovalFixture):
    def setUp(self):
        super().setUp()
        for row in Record.objects.filter(database=self.db("employees")):
            update_record(self.owner, row.id, {"values": {"hired_on": "2020-01-01"}}, USER)

    def _values(self, record_id: int) -> dict:
        return export_values(Record.objects.get(id=record_id))

    def _leave(self) -> int:
        from leave.service import request_leave

        saved = request_leave(self.member, self.workspace.id, "연차", date(2026, 12, 21), None, "", USER)
        return int(saved["leave"]["record_id"])

    def test_reject_with_reason_saves_it_and_tells_the_requester(self):
        record_id = self._expense(self.member)
        result = decide(self.admin, self.workspace.id, "expense", record_id, "반려", USER, "  영수증이 없습니다.  ")
        self.assertEqual(result["status"], "반려")
        self.assertEqual(result["reject_reason"], "영수증이 없습니다.")
        self.assertEqual(self._values(record_id)["reject_reason"], "영수증이 없습니다.")

        notice = Notification.objects.filter(user=self.member, metadata__kind="approval_decision").latest("id")
        self.assertIn("반려되었습니다", notice.message)
        self.assertIn("사유: 영수증이 없습니다.", notice.message)
        self.assertEqual(notice.metadata["reason"], "영수증이 없습니다.")

    def test_reject_without_reason_still_works(self):
        record_id = self._expense(self.member)
        result = decide(self.admin, self.workspace.id, "expense", record_id, "반려", USER)
        self.assertEqual(result["status"], "반려")
        self.assertEqual(result["reject_reason"], "")
        notice = Notification.objects.filter(user=self.member, metadata__kind="approval_decision").latest("id")
        self.assertNotIn("사유:", notice.message)
        self.assertNotIn("reason", notice.metadata)

    def test_resubmit_then_approve_clears_the_old_reason(self):
        record_id = self._expense(self.member)
        decide(self.admin, self.workspace.id, "expense", record_id, "반려", USER, "금액 확인 필요")
        # 멤버가 고쳐서 다시 올리면 대기가 되고, 사유는 다음 결정까지 남습니다.
        update_record(self.member, record_id, {"values": {"amount": 14000}}, MCP)
        values = self._values(record_id)
        self.assertEqual(values["approval_status"], "대기")
        self.assertEqual(values["reject_reason"], "금액 확인 필요")

        result = decide(self.admin, self.workspace.id, "expense", record_id, "승인", USER, "무시되는 값")
        self.assertEqual(result["status"], "승인")
        self.assertEqual(result["reject_reason"], "")
        self.assertFalse(self._values(record_id).get("reject_reason"))

    def test_member_cannot_write_the_reason(self):
        record_id = self._expense(self.member)
        with self.assertRaises(HttpError) as caught:
            update_record(self.member, record_id, {"values": {"reject_reason": "내가 씀"}}, MCP)
        self.assertEqual(caught.exception.status_code, 403)
        self.assertEqual(caught.exception.message, "반려 사유는 관리자만 적을 수 있습니다.")

        decide(self.admin, self.workspace.id, "expense", record_id, "반려", USER, "중복 신청")
        # 표에서 바뀌지 않은 값을 같이 보내는 것은 괜찮습니다.
        update_record(
            self.member,
            record_id,
            {"values": {"amount": 13000, "reject_reason": "중복 신청"}},
            MCP,
        )

    def test_duplicate_drops_the_reason(self):
        record_id = self._expense(self.member)
        decide(self.admin, self.workspace.id, "expense", record_id, "반려", USER, "중복 신청")
        copy = duplicate_record(self.owner, record_id, USER)
        values = export_values(Record.objects.get(id=copy["id"]))
        self.assertFalse(values.get("reject_reason"))
        self.assertEqual(values["approval_status"], "대기")

    def test_leave_reject_reason_through_approval_and_leave_api(self):
        record_id = self._leave()
        result = decide(self.owner, self.workspace.id, "leave", record_id, "반려", USER, "프로젝트 마감 주간")
        self.assertEqual(result["reject_reason"], "프로젝트 마감 주간")
        self.assertEqual(self._values(record_id)["reject_reason"], "프로젝트 마감 주간")
        notice = Notification.objects.filter(user=self.member, metadata__kind="leave_decision").latest("id")
        self.assertIn("사유: 프로젝트 마감 주간", notice.message)

        with self.assertRaises(HttpError) as caught:
            update_record(self.member, record_id, {"values": {"reject_reason": ""}}, USER)
        self.assertEqual(caught.exception.status_code, 403)

    def test_reason_longer_than_limit_is_rejected(self):
        record_id = self._expense(self.member)
        with self.assertRaises(HttpError) as caught:
            decide(self.admin, self.workspace.id, "expense", record_id, "반려", USER, "가" * 501)
        self.assertEqual(caught.exception.status_code, 400)


class RejectReasonApiTests(ApprovalFixture):
    async def test_decide_api_accepts_reason(self):
        from asgiref.sync import sync_to_async

        record_id = await sync_to_async(self._expense)(self.member)
        response = await self._post(
            "/decide",
            self.admin,
            {
                "workspace_id": self.workspace.id,
                "kind": "expense",
                "record_id": record_id,
                "decision": "반려",
                "reason": "증빙 누락",
            },
            mcp=False,
        )
        self.assertEqual(response.status_code, 200, response.json())
        self.assertEqual(response.json()["reject_reason"], "증빙 누락")
