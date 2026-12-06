import asyncio
import unittest
from contextlib import asynccontextmanager

from app.database import Database


class FakeConnection:
    def __init__(self, fetchrow_result=None):
        self.fetchrow_result = fetchrow_result
        self.queries = []

    @asynccontextmanager
    async def transaction(self):
        yield

    async def fetchrow(self, query, *args):
        self.queries.append((query, args))
        return self.fetchrow_result

    async def execute(self, query, *args):
        self.queries.append((query, args))
        return "UPDATE 0"


class FakePool:
    def __init__(self, connection):
        self.connection = connection

    @asynccontextmanager
    async def acquire(self):
        yield self.connection


class ChainPayoutSafetyTests(unittest.TestCase):
    def test_chain_payout_steps_require_strict_order(self):
        async def run():
            conn = FakeConnection()
            db = Database()
            db.pool = FakePool(conn)
            with self.assertRaisesRegex(RuntimeError, "unexpected payout state"):
                await db.record_chain_payout_step("SD-ABC123", "seller", "seller-tx")
            query, args = conn.queries[0]
            self.assertIn("payout_state = $4 RETURNING deal_code", query)
            self.assertEqual(args, ("SD-ABC123", "seller-tx", "seller_paid", "nft_sent"))
        asyncio.run(run())

    def test_chain_payout_completion_requires_all_persisted_steps(self):
        async def run():
            conn = FakeConnection()
            db = Database()
            db.pool = FakePool(conn)
            result = await db.complete_deal_payouts("SD-ABC123", "nft-tx", "seller-tx", "skipped")
            self.assertIsNone(result)
            query, args = conn.queries[0]
            self.assertIn("payout_state = 'fee_paid'", query)
            self.assertIn("payment_source = 'chain'", query)
            self.assertIn("nft_payout_tx = $2", query)
            self.assertIn("ton_payout_tx = $3", query)
            self.assertIn("fee_payout_tx = $4", query)
            self.assertIn("nft_payout_receipt_tx", query)
            self.assertIn("ton_payout_receipt_tx", query)
            self.assertIn("fee_payout_receipt_tx", query)
            self.assertEqual(args, ("SD-ABC123", "nft-tx", "seller-tx", "skipped"))
        asyncio.run(run())

    def test_chain_payout_receipts_are_persisted_separately_from_send_hashes(self):
        async def run():
            conn = FakeConnection()
            db = Database()
            db.pool = FakePool(conn)
            with self.assertRaisesRegex(RuntimeError, "Cannot persist nft recipient receipt"):
                await db.record_chain_payout_receipt("SD-ABC123", "nft", "recipient-hash")
            query, args = conn.queries[0]
            self.assertIn("nft_payout_receipt_tx=$2", query)
            self.assertIn("payout_state IN ('nft_sent','seller_paid','fee_paid','manual_review')", query)
            self.assertEqual(args, ("SD-ABC123", "recipient-hash"))
        asyncio.run(run())

    def test_admin_chain_reconciliation_only_updates_paid_chain_deals(self):
        async def run():
            conn = FakeConnection(fetchrow_result=None)
            db = Database()
            db.pool = FakePool(conn)
            result = await db.admin_complete_chain_payout_reconciliation(
                "SD-ABC123", "nft-receipt", "seller-receipt", "fee-receipt", 77
            )
            self.assertIsNone(result)
            query, args = conn.queries[0]
            self.assertIn("SELECT * FROM deals WHERE deal_code=$1 FOR UPDATE", query)
            self.assertEqual(args, ("SD-ABC123",))
        asyncio.run(run())

    def test_successful_chain_reconciliation_writes_audit_in_same_transaction(self):
        class SequencedConnection(FakeConnection):
            def __init__(self, results):
                super().__init__()
                self.results = iter(results)

            async def fetchrow(self, query, *args):
                self.queries.append((query, args))
                return next(self.results)

        async def run():
            deal = {
                "status": "paid", "payment_source": "chain",
                "payout_state": "manual_review", "fee_ton": "0.5",
                "seller_id": 10, "buyer_id": 11,
            }
            completed = {**deal, "status": "completed", "payout_state": "completed"}
            conn = SequencedConnection([deal, completed])
            db = Database()
            db.pool = FakePool(conn)
            result = await db.admin_complete_chain_payout_reconciliation(
                "SD-ABC123", "nft-rec", "seller-rec", "fee-rec", 77
            )
            self.assertEqual(result["status"], "completed")
            reconciliation_update = next(
                query for query, _ in conn.queries if "UPDATE deals SET" in query
            )
            self.assertIn("nft_payout_receipt_tx=$2", reconciliation_update)
            self.assertIn("ton_payout_receipt_tx=$3", reconciliation_update)
            self.assertIn("fee_payout_receipt_tx=$4", reconciliation_update)
            self.assertNotIn("nft_payout_tx=", reconciliation_update)
            self.assertNotIn("ton_payout_tx=", reconciliation_update)
            self.assertNotIn("fee_payout_tx=", reconciliation_update)
            audit_queries = [query for query, _ in conn.queries if "INSERT INTO admin_audit_log" in query]
            self.assertEqual(len(audit_queries), 1)
            self.assertTrue(any("UPDATE users SET deals_completed" in query for query, _ in conn.queries))
        asyncio.run(run())

    def test_admin_chain_reconciliation_rejects_missing_fee_receipt(self):
        async def run():
            conn = FakeConnection(fetchrow_result={
                "status": "paid", "payment_source": "chain", "payout_state": "manual_review",
                "fee_ton": "0.5",
            })
            db = Database()
            db.pool = FakePool(conn)
            with self.assertRaisesRegex(ValueError, "Fee receipt is required"):
                await db.admin_complete_chain_payout_reconciliation(
                    "SD-ABC123", "nft-receipt", "seller-receipt", "skipped", 77
                )
            self.assertEqual(len(conn.queries), 1)
        asyncio.run(run())

    def test_admin_refund_reconciliation_is_limited_to_quarantined_refunds(self):
        async def run():
            conn = FakeConnection(fetchrow_result=None)
            db = Database()
            db.pool = FakePool(conn)
            result = await db.admin_reconcile_nft_refund("SD-ABC123", "refund-receipt", 77)
            self.assertIsNone(result)
            query, args = conn.queries[0]
            self.assertIn("status='refund_review'", query)
            self.assertIn("refund_receipt_tx=$2", query)
            self.assertEqual(args, ("SD-ABC123", "refund-receipt", 77))
        asyncio.run(run())

    def test_chain_payout_completion_rejects_missing_step_reference(self):
        async def run():
            conn = FakeConnection()
            db = Database()
            db.pool = FakePool(conn)
            with self.assertRaisesRegex(ValueError, "All payout steps"):
                await db.complete_deal_payouts("SD-ABC123", "nft-tx", "", "skipped")
            self.assertEqual(conn.queries, [])
        asyncio.run(run())


    def test_chain_payout_claim_is_compare_and_set_and_refuses_a_second_claim(self):
        async def run():
            conn = FakeConnection(fetchrow_result=None)
            db = Database()
            db.pool = FakePool(conn)
            result = await db.claim_chain_payout("SD-ABC123")
            self.assertIsNone(result)
            query, args = conn.queries[0]
            self.assertIn("payout_state = 'pending'", query)
            self.assertIn("status = 'paid'", query)
            self.assertIn("payment_source = 'chain'", query)
            self.assertEqual(args, ("SD-ABC123",))
        asyncio.run(run())

    def test_interrupted_chain_payout_states_are_quarantined_not_reset_to_pending(self):
        async def run():
            conn = FakeConnection()
            db = Database()
            db.pool = FakePool(conn)
            await db.mark_stale_chain_payouts_for_review(stale_minutes=5)
            query, args = conn.queries[0]
            self.assertIn("SET payout_state='manual_review'", query)
            self.assertIn("payout_state IN ('sending','nft_sent','seller_paid','fee_paid')", query)
            self.assertNotIn("SET payout_state='pending'", query)
            self.assertEqual(args, (5,))
        asyncio.run(run())


    def test_wallet_payout_records_receipt_without_overwriting_submission_hash(self):
        async def run():
            conn = FakeConnection()
            db = Database()
            db.pool = FakePool(conn)
            await db.mark_wallet_nft_sent("SD-WALLET1", "recipient-receipt")
            query, args = conn.queries[0]
            self.assertIn("nft_payout_receipt_tx=$2", query)
            self.assertNotIn("SET nft_payout_tx=$2", query)
            self.assertEqual(args, ("SD-WALLET1", "recipient-receipt"))
        asyncio.run(run())

    def test_admin_wallet_reconciliation_preserves_existing_submission_hash(self):
        class SuccessfulConnection(FakeConnection):
            async def fetchrow(self, query, *args):
                self.queries.append((query, args))
                return {"status": "paid"}

            async def execute(self, query, *args):
                self.queries.append((query, args))
                return "UPDATE 1"

        async def run():
            conn = SuccessfulConnection()
            db = Database()
            db.pool = FakePool(conn)
            await db.admin_confirm_wallet_nft_sent("SD-WALLET1", "recipient-receipt", 77)
            query, args = conn.queries[0]
            self.assertNotIn("nft_payout_tx=", query)
            self.assertIn("nft_payout_receipt_tx=$2", query)
            self.assertEqual(args, ("SD-WALLET1", "recipient-receipt", 77))
        asyncio.run(run())

    def test_stale_internal_wallet_payout_is_quarantined_not_retried(self):
        async def run():
            conn = FakeConnection()
            db = Database()
            db.pool = FakePool(conn)
            await db.mark_stale_wallet_payouts_for_review(stale_minutes=5)
            query, args = conn.queries[0]
            self.assertIn("SET payout_state='manual_review'", query)
            self.assertIn("payment_source='wallet'", query)
            self.assertIn("payout_state='nft_sending'", query)
            self.assertNotIn("SET payout_state='pending'", query)
            self.assertEqual(args, (5,))
        asyncio.run(run())

    def test_stale_nft_refund_is_quarantined_not_requeued(self):
        async def run():
            conn = FakeConnection()
            db = Database()
            db.pool = FakePool(conn)
            await db.mark_stale_nft_refunds_for_review(stale_minutes=5)
            query, args = conn.queries[0]
            self.assertIn("SET status='refund_review'", query)
            self.assertIn("status='refund_processing'", query)
            self.assertIn("refund_tx", query)
            self.assertNotIn("SET status='refund_requested'", query)
            self.assertEqual(args, (5,))
        asyncio.run(run())


if __name__ == "__main__":
    unittest.main()
