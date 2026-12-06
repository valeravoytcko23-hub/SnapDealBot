import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


class AdminAuditSchemaTests(unittest.TestCase):
    def test_audit_writer_uses_details_column_defined_by_schema(self):
        main = (ROOT / "app/main.py").read_text(encoding="utf-8")
        schema = (ROOT / "schema.sql").read_text(encoding="utf-8")
        audit_table = schema.split("CREATE TABLE IF NOT EXISTS admin_audit_log", 1)[1].split(");", 1)[0]

        self.assertIn("details JSONB NOT NULL", audit_table)
        self.assertIn("target_type VARCHAR(32) NOT NULL", audit_table)
        self.assertIn("target_id TEXT NOT NULL", audit_table)
        self.assertIn("target_id, details)", main)
        self.assertIn("jsonb_build_object('reason', $5::text)", main)
        self.assertNotIn("target_id, reason)", main)

    def test_audit_reader_extracts_reason_from_json_details(self):
        main = (ROOT / "app/main.py").read_text(encoding="utf-8")
        self.assertIn("details->>'reason'", main)
        self.assertNotIn("target_id, reason, created_at", main)


if __name__ == "__main__":
    unittest.main()
