from django.contrib.auth import get_user_model
from django.test import TestCase
from ninja.errors import HttpError

from workspace.models import Database, Page, Workspace, WorkspaceMember
from workspace.tree import duplicate_page

User = get_user_model()


class AdminDocumentDuplicateTests(TestCase):
    """관리자 전용 문서는 멤버가 복제해 잠금을 풀 수 없습니다."""

    def setUp(self):
        self.owner = User.objects.create_user(
            email="owner@example.com", password="password1234!", status=User.UserStatusChoice.ACTIVE
        )
        self.member = User.objects.create_user(
            email="member@example.com", password="password1234!", status=User.UserStatusChoice.ACTIVE
        )
        self.workspace = Workspace.objects.create(name="회사", slug="perm")
        WorkspaceMember.objects.create(
            workspace=self.workspace, user=self.owner, role=WorkspaceMember.Role.OWNER
        )
        WorkspaceMember.objects.create(
            workspace=self.workspace, user=self.member, role=WorkspaceMember.Role.MEMBER
        )
        self.page = Page.objects.create(
            workspace=self.workspace,
            kind=Page.Kind.DOCUMENT,
            name="급여 기준",
            access=Database.Access.ADMIN,
        )

    def test_member_cannot_duplicate_admin_document(self):
        with self.assertRaises(HttpError) as caught:
            duplicate_page(self.member, self.page.id)
        self.assertEqual(caught.exception.status_code, 403)

    def test_owner_copy_keeps_admin_access(self):
        copied = duplicate_page(self.owner, self.page.id)
        self.assertEqual(Page.objects.get(id=copied["id"]).access, Database.Access.ADMIN)
