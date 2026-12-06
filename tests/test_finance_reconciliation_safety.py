import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


class FinanceReconciliationSafetyTests(unittest.TestCase):
    def test_reconciliation_counts_all_interrupted_chain_and_wallet_payout_states(self):
        source = (ROOT / "app" / "wallet_service.py").read_text(encoding="utf-8")
        method = source.split("async def finance_reconciliation", 1)[1].split(
            "async def admin_audit_log", 1
        )[0]
        for state in (
            "sending", "nft_sent", "seller_paid", "fee_paid",
            "nft_sending", "manual_review",
        ):
            with self.subTest(state=state):
                self.assertIn(state, method)

    def test_reconciliation_counts_queued_processing_and_review_refunds(self):
        source = (ROOT / "app" / "wallet_service.py").read_text(encoding="utf-8")
        method = source.split("async def finance_reconciliation", 1)[1].split(
            "async def admin_audit_log", 1
        )[0]
        for state in ("refund_requested", "refund_processing", "refund_review"):
            with self.subTest(state=state):
                self.assertIn(state, method)

    def test_admin_refund_queue_displays_database_review_error(self):
        source = (ROOT / "frontend" / "admin.js").read_text(encoding="utf-8")
        self.assertIn("esc(x.payout_error || \"\")", source)


if __name__ == "__main__":
    unittest.main()
