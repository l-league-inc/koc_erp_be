from asgiref.sync import sync_to_async

from workspace.models import WORKSPACE_INFO_FIELDS, Workspace
from workspace.tests.test_members import MemberFixture

VALID_BUSINESS_NUMBER = "1234567891"

FULL_INFO: dict[str, str] = {
    "business_number": "123-45-67891",
    "representative_name": "홍길동",
    "address": "서울특별시 강남구 테헤란로 1",
    "business_type": "제조업",
    "business_item": "산업용 기계",
    "representative_email": "ceo@koc.example.com",
    "manager_email": "tax@koc.example.com",
    "phone": "02-1234-5678",
    "memo": "세금계산서는 담당자 이메일로 받습니다.",
}


class WorkspaceInfoTests(MemberFixture):
    def detail_url(self) -> str:
        return f"/{self.workspace.id}"

    async def _refresh(self) -> Workspace:
        return await sync_to_async(Workspace.objects.get)(id=self.workspace.id)

    async def test_detail_returns_empty_info_by_default(self):
        response = await self.client.get(self.detail_url(), headers=self.headers(self.member))

        self.assertEqual(response.status_code, 200)
        body = response.json()
        for field in WORKSPACE_INFO_FIELDS:
            self.assertEqual(body[field], "", field)
        self.assertEqual(body["role"], "member")

    async def test_owner_updates_all_info(self):
        response = await self.client.patch(
            self.detail_url(), json=FULL_INFO, headers=self.headers(self.owner)
        )

        self.assertEqual(response.status_code, 200, response.json())
        body = response.json()
        for field, value in FULL_INFO.items():
            self.assertEqual(body[field], value, field)
        self.assertEqual(body["name"], "KOC")

        listed = await self.client.get("", headers=self.headers(self.member))
        self.assertEqual(listed.json()[0]["business_number"], "123-45-67891")

    async def test_admin_updates_info(self):
        response = await self.client.patch(
            self.detail_url(),
            json={"representative_name": " 김대표 "},
            headers=self.headers(self.admin),
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["representative_name"], "김대표")

    async def test_member_cannot_update_info(self):
        response = await self.client.patch(
            self.detail_url(),
            json={"representative_name": "김대표"},
            headers=self.headers(self.member),
        )

        self.assertEqual(response.status_code, 403)
        self.assertEqual((await self._refresh()).representative_name, "")

    async def test_outsider_cannot_read_info(self):
        response = await self.client.get(self.detail_url(), headers=self.headers(self.newcomer))

        self.assertEqual(response.status_code, 403)

    async def test_patch_keeps_unsent_fields(self):
        await self.client.patch(self.detail_url(), json=FULL_INFO, headers=self.headers(self.owner))

        response = await self.client.patch(
            self.detail_url(), json={"phone": "031-000-0000"}, headers=self.headers(self.owner)
        )

        body = response.json()
        self.assertEqual(body["phone"], "031-000-0000")
        self.assertEqual(body["address"], FULL_INFO["address"])
        self.assertEqual(body["business_number"], FULL_INFO["business_number"])

    async def test_empty_string_and_null_clear_field(self):
        await self.client.patch(self.detail_url(), json=FULL_INFO, headers=self.headers(self.owner))

        response = await self.client.patch(
            self.detail_url(),
            json={"memo": "", "manager_email": None},
            headers=self.headers(self.owner),
        )

        body = response.json()
        self.assertEqual(body["memo"], "")
        self.assertEqual(body["manager_email"], "")
        self.assertEqual(body["representative_email"], FULL_INFO["representative_email"])

    async def test_business_number_is_normalized(self):
        response = await self.client.patch(
            self.detail_url(),
            json={"business_number": VALID_BUSINESS_NUMBER},
            headers=self.headers(self.owner),
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["business_number"], "123-45-67891")

    async def test_invalid_business_number_is_rejected(self):
        for value in ["123-45-6789", "abc-de-fghij", "123-45-67890"]:
            response = await self.client.patch(
                self.detail_url(),
                json={"business_number": value},
                headers=self.headers(self.owner),
            )
            self.assertEqual(response.status_code, 400, value)

        self.assertEqual((await self._refresh()).business_number, "")

    async def test_invalid_email_is_rejected(self):
        for field in ["representative_email", "manager_email"]:
            response = await self.client.patch(
                self.detail_url(),
                json={field: "not-an-email"},
                headers=self.headers(self.owner),
            )
            self.assertEqual(response.status_code, 400, field)

    async def test_invalid_phone_is_rejected(self):
        for value in ["02-12", "전화번호", "02-1234-5678 내선 3"]:
            response = await self.client.patch(
                self.detail_url(),
                json={"phone": value},
                headers=self.headers(self.owner),
            )
            self.assertEqual(response.status_code, 400, value)

    async def test_failed_update_changes_nothing(self):
        response = await self.client.patch(
            self.detail_url(),
            json={"representative_name": "김대표", "phone": "잘못된번호"},
            headers=self.headers(self.owner),
        )

        self.assertEqual(response.status_code, 400)
        self.assertEqual((await self._refresh()).representative_name, "")
