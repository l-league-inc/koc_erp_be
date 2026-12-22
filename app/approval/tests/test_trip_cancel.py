"""출장 취소: 대기는 바로 취소, 승인된 출장은 취소 요청 → 관리자 승인·반려 → 신청자가 결과를 봅니다."""

from datetime import date

from asgiref.sync import sync_to_async
from ninja.errors import HttpError

from approval import trip_cancel
from approval.service import decide, pending, request_trip
from approval.tests.test_api import MCP, USER, ApprovalFixture
from attendance.trip import today_trip, trip_database
from dashboard.service import pending as dashboard_pending
from dashboard.service import viewer
from notification.models import Notification
from workspace.models import Record
from workspace.utils import export_values, update_record


class TripCancelTests(ApprovalFixture):
    def _trip(self, start: date = date(2026, 12, 28), *, approved: bool = False) -> int:
        item = request_trip(
            self.member,
            self.workspace.id,
            destination="광주",
            purpose="배터리 시험 입회",
            start_date=start,
            end_date=None,
            estimated_cost=None,
            source=MCP,
        )
        if approved:
            decide(self.owner, self.workspace.id, "trip", item["record_id"], "승인", USER)
        return int(item["record_id"])

    def _values(self, record_id: int) -> dict:
        return export_values(Record.objects.get(id=record_id))

    def _notices(self, user) -> list[str]:
        return list(Notification.objects.filter(user=user).order_by("id").values_list("message", flat=True))

    def test_waiting_trip_is_cancelled_at_once_and_can_be_requested_again(self):
        record_id = self._trip()
        state = trip_cancel.cancel_state(self.member, self.workspace.id, record_id)
        self.assertEqual((state["cancel_mode"], state["blocked_reason"]), ("cancel", ""))

        result = trip_cancel.cancel_trip(self.member, self.workspace.id, record_id, "일정 변경", MCP)
        self.assertEqual((result["result"], result["approval_status"]), ("cancelled", "취소"))
        self.assertEqual(result["cancel_reason"], "일정 변경")
        self.assertEqual((result["cancel_mode"], result["blocked_reason"]), ("", "이미 취소된 출장입니다."))
        # 취소된 출장은 결재 대기에서 빠지고, 같은 날 다시 신청할 수 있습니다.
        self.assertEqual(pending(self.owner, self.workspace.id)["count"], 0)
        self._trip()
        with self.assertRaises(HttpError) as again:
            trip_cancel.cancel_trip(self.member, self.workspace.id, record_id, "", MCP)
        self.assertEqual(again.exception.status_code, 409)

    def test_approved_trip_needs_a_cancel_request_that_the_manager_rejects_or_approves(self):
        record_id = self._trip(approved=True)
        state = trip_cancel.cancel_state(self.member, self.workspace.id, record_id)
        self.assertEqual(state["cancel_mode"], "request")

        requested = trip_cancel.cancel_trip(self.member, self.workspace.id, record_id, "고객사 일정 연기", MCP)
        self.assertEqual(
            (requested["result"], requested["approval_status"], requested["cancel_status"]),
            ("requested", "승인", "대기"),
        )
        self.assertIn("이멤버님이 출장 취소 요청을 올렸습니다.", self._notices(self.owner)[-1])
        with self.assertRaises(HttpError) as twice:
            trip_cancel.cancel_trip(self.member, self.workspace.id, record_id, "", MCP)
        self.assertEqual(twice.exception.status_code, 409)

        waiting = pending(self.owner, self.workspace.id)["items"]
        self.assertEqual([(item["kind"], item["kind_label"]) for item in waiting], [("trip_cancel", "출장 취소")])
        self.assertEqual(waiting[0]["values"]["cancel_reason"], "고객사 일정 연기")
        self.assertEqual(pending(self.member, self.workspace.id)["items"][0]["kind"], "trip_cancel")
        forms = dashboard_pending(viewer(self.owner, self.workspace.id))["items"][0]
        self.assertEqual(forms["breakdown"]["trip_cancel"], 1)

        with self.assertRaises(HttpError) as member_decides:
            decide(self.member, self.workspace.id, "trip_cancel", record_id, "승인", MCP)
        self.assertEqual(member_decides.exception.status_code, 403)

        rejected = decide(self.owner, self.workspace.id, "trip_cancel", record_id, "반려", MCP, "이미 예약 완료")
        self.assertEqual((rejected["status"], rejected["reject_reason"]), ("반려", "이미 예약 완료"))
        state = trip_cancel.cancel_state(self.member, self.workspace.id, record_id)
        self.assertEqual(
            (state["approval_status"], state["cancel_status"], state["cancel_reject_reason"], state["cancel_mode"]),
            ("승인", "반려", "이미 예약 완료", "request"),
        )
        self.assertEqual(
            self._notices(self.member)[-1],
            f"출장 취소 요청이 반려되었습니다. ({state['title']}) 사유: 이미 예약 완료",
        )

        # 반려된 뒤 다시 요청하면 지난 반려 사유는 지웁니다.
        trip_cancel.cancel_trip(self.member, self.workspace.id, record_id, "", USER)
        self.assertEqual(self._values(record_id).get("cancel_reject_reason") or "", "")
        approved = decide(self.owner, self.workspace.id, "trip_cancel", record_id, "승인", USER)
        self.assertEqual(approved["status"], "승인")
        values = self._values(record_id)
        self.assertEqual((values["approval_status"], values["cancel_status"]), ("취소", "승인"))
        self.assertTrue(self._notices(self.member)[-1].startswith("출장 취소 요청이 승인되었습니다."))
        with self.assertRaises(HttpError) as closed:
            decide(self.owner, self.workspace.id, "trip_cancel", record_id, "승인", USER)
        self.assertEqual(closed.exception.status_code, 409)

    def test_manager_cancels_approved_trip_directly(self):
        record_id = self._trip(approved=True)
        self.assertEqual(trip_cancel.cancel_state(self.admin, self.workspace.id, record_id)["cancel_mode"], "cancel")
        result = trip_cancel.cancel_trip(self.admin, self.workspace.id, record_id, "출장 계획 철회", MCP)
        self.assertEqual((result["result"], result["approval_status"]), ("cancelled", "취소"))
        self.assertEqual(
            self._notices(self.member)[-1], f"출장 신청이 취소되었습니다. ({result['title']}) 사유: 출장 계획 철회"
        )

    def test_manager_cancel_closes_a_pending_request_and_keeps_its_reason(self):
        record_id = self._trip(approved=True)
        trip_cancel.cancel_trip(self.member, self.workspace.id, record_id, "신청자 사유", MCP)
        result = trip_cancel.cancel_trip(self.owner, self.workspace.id, record_id, "관리자 메모", USER)
        self.assertEqual((result["approval_status"], result["cancel_status"]), ("취소", "승인"))
        self.assertEqual(result["cancel_reason"], "신청자 사유")
        self.assertEqual(pending(self.owner, self.workspace.id)["count"], 0)

    def test_only_applicant_or_manager_and_not_after_reject_or_return(self):
        record_id = self._trip(approved=True)
        for call in (
            lambda: trip_cancel.cancel_trip(self.other, self.workspace.id, record_id, "", MCP),
            lambda: trip_cancel.cancel_state(self.other, self.workspace.id, record_id),
        ):
            with self.assertRaises(HttpError) as caught:
                call()
            self.assertEqual(caught.exception.status_code, 403)

        update_record(self.owner, record_id, {"values": {"returned_at": "2026-12-28T18:00:00"}}, USER)
        state = trip_cancel.cancel_state(self.member, self.workspace.id, record_id)
        self.assertEqual((state["cancel_mode"], state["blocked_reason"]), ("", "복귀 처리된 출장은 취소할 수 없습니다."))

        rejected_id = self._trip(date(2026, 12, 29))
        decide(self.owner, self.workspace.id, "trip", rejected_id, "반려", USER)
        with self.assertRaises(HttpError) as caught:
            trip_cancel.cancel_trip(self.owner, self.workspace.id, rejected_id, "", USER)
        self.assertEqual(caught.exception.status_code, 409)

    def test_members_cannot_cancel_through_plain_record_edits(self):
        approved_id = self._trip(approved=True)
        for values in (
            {"cancel_status": "대기"},
            {"cancel_reason": "몰래"},
            {"cancel_reject_reason": "몰래"},
        ):
            with self.assertRaises(HttpError) as caught:
                update_record(self.member, approved_id, {"values": values}, MCP)
            self.assertEqual(caught.exception.status_code, 403, values)

        waiting_id = self._trip(date(2026, 12, 30))
        with self.assertRaises(HttpError) as caught:
            update_record(self.member, waiting_id, {"values": {"approval_status": "취소"}}, MCP)
        self.assertEqual(caught.exception.status_code, 403)
        trip_cancel.cancel_trip(self.member, self.workspace.id, waiting_id, "", MCP)
        with self.assertRaises(HttpError) as caught:
            update_record(self.member, waiting_id, {"values": {"purpose": "다시 수정"}}, MCP)
        self.assertEqual(caught.exception.status_code, 403)
        self.assertEqual(caught.exception.message, "취소된 출장 신청은 수정할 수 없습니다.")

    def test_cancelled_trip_is_not_today_trip(self):
        record_id = self._trip(date(2026, 12, 22), approved=True)
        employee_id = int(self._values(record_id)["applicant"][0]["id"])
        database = trip_database(self.workspace.id)
        self.assertEqual(today_trip(database, employee_id, "2026-12-22")["record_id"], record_id)
        trip_cancel.cancel_trip(self.owner, self.workspace.id, record_id, "", USER)
        self.assertIsNone(today_trip(database, employee_id, "2026-12-22"))


class TripCancelApiTests(ApprovalFixture):
    async def test_cancel_request_and_status_over_api(self):
        created = await self._post(
            "/trip",
            self.member,
            {"workspace_id": self.workspace.id, "destination": "광주", "start_date": "2026-12-28"},
        )
        record_id = created.json()["record_id"]
        decided = await self._post(
            "/decide",
            self.owner,
            {"workspace_id": self.workspace.id, "kind": "trip", "record_id": record_id, "decision": "승인"},
            mcp=False,
        )
        self.assertEqual(decided.status_code, 200, decided.json())

        response = await self._post(
            f"/trip/{record_id}/cancel", self.member, {"workspace_id": self.workspace.id, "reason": "일정 변경"}
        )
        self.assertEqual(response.status_code, 200, response.json())
        self.assertEqual((response.json()["result"], response.json()["cancel_status"]), ("requested", "대기"))

        status = await self.client.get(
            f"/trip/{record_id}/cancel?workspace_id={self.workspace.id}", headers=self.headers(self.member, mcp=True)
        )
        self.assertEqual(status.status_code, 200)
        self.assertEqual(
            (status.json()["result"], status.json()["cancel_mode"], status.json()["blocked_reason"]),
            ("", "", "이미 취소 요청을 보냈습니다. 관리자 처리를 기다려 주세요."),
        )
        again = await self._post(f"/trip/{record_id}/cancel", self.member, {"workspace_id": self.workspace.id})
        self.assertEqual(again.status_code, 409)

        approved = await self._post(
            "/decide",
            self.admin,
            {"workspace_id": self.workspace.id, "kind": "trip_cancel", "record_id": record_id, "decision": "승인"},
        )
        self.assertEqual(approved.status_code, 200, approved.json())
        record = await sync_to_async(Record.objects.get)(id=record_id)
        values = await sync_to_async(export_values)(record)
        self.assertEqual(values["approval_status"], "취소")
