import unittest

from app.config import settings
from app.main import _admin_permissions


class AdminPermissionTests(unittest.TestCase):
    def setUp(self):
        self.old_role_map = settings.ADMIN_ROLE_MAP
        self.old_admin_ids = settings.ADMIN_TG_IDS

    def tearDown(self):
        settings.ADMIN_ROLE_MAP = self.old_role_map
        settings.ADMIN_TG_IDS = self.old_admin_ids

    def test_finance_role_cannot_resolve_disputes(self):
        settings.ADMIN_TG_IDS = ""
        settings.ADMIN_ROLE_MAP = '{"101":["finance"]}'
        permissions = _admin_permissions(101)
        self.assertIn("finance", permissions)
        self.assertIn("read", permissions)
        self.assertNotIn("disputes", permissions)

    def test_dispute_role_cannot_approve_withdrawals(self):
        settings.ADMIN_TG_IDS = ""
        settings.ADMIN_ROLE_MAP = '{"202":["disputes"]}'
        permissions = _admin_permissions(202)
        self.assertIn("disputes", permissions)
        self.assertNotIn("finance", permissions)

    def test_legacy_admin_ids_remain_superadmins(self):
        settings.ADMIN_TG_IDS = "303"
        settings.ADMIN_ROLE_MAP = "{}"
        self.assertEqual(_admin_permissions(303), {"*"})

    def test_unknown_roles_grant_no_permissions(self):
        settings.ADMIN_TG_IDS = ""
        settings.ADMIN_ROLE_MAP = '{"404":["owner","root"]}'
        self.assertEqual(_admin_permissions(404), set())

    def test_malformed_role_map_fails_closed(self):
        settings.ADMIN_TG_IDS = ""
        settings.ADMIN_ROLE_MAP = "{not-json"
        self.assertEqual(_admin_permissions(505), set())
        settings.ADMIN_ROLE_MAP = '["unexpected-list"]'
        self.assertEqual(_admin_permissions(505), set())


if __name__ == "__main__":
    unittest.main()
