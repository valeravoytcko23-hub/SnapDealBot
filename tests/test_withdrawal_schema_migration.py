import unittest
from pathlib import Path


class WithdrawalSchemaMigrationTests(unittest.TestCase):
    def test_processing_status_migration_is_idempotent(self):
        schema = (Path(__file__).resolve().parents[1] / "schema.sql").read_text()

        self.assertIn("DO $$\nBEGIN", schema)
        self.assertIn("END $$;", schema)
        self.assertIn(
            "CHECK (status IN ('pending_review','approved','processing','paid','rejected','manual_review')) NOT VALID;",
            schema,
        )
        self.assertIn("VALIDATE CONSTRAINT wallet_withdrawals_status_check;", schema)

        # The older unconditional drop/add block would rewrite the constraint
        # on every startup and defeat the guarded migration above.
        self.assertNotIn(
            "ALTER TABLE wallet_withdrawals\n"
            "    DROP CONSTRAINT IF EXISTS wallet_withdrawals_status_check;\n"
            "ALTER TABLE wallet_withdrawals\n"
            "    ADD CONSTRAINT wallet_withdrawals_status_check",
            schema,
        )


if __name__ == "__main__":
    unittest.main()
