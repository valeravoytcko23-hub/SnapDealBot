import unittest
from contextlib import asynccontextmanager

from app.database import Database


def address(byte):
    return "0:" + byte * 64


class FakeTransaction:
    async def __aenter__(self):
        return self

    async def __aexit__(self, *_):
        return False


class FakeConnection:
    def __init__(self, evidence, deal, updated, existing_tx=None):
        self.rows = [evidence, deal, updated]
        self.existing_tx = existing_tx
        self.executed = []

    def transaction(self):
        return FakeTransaction()

    async def fetchrow(self, *_args):
        return self.rows.pop(0)

    async def fetchval(self, *_args):
        return self.existing_tx

    async def execute(self, *args):
        self.executed.append(args)
        return "UPDATE 1"


class FakePool:
    def __init__(self, connection):
        self.connection = connection

    @asynccontextmanager
    async def acquire(self):
        yield self.connection


class VerifiedTonSettlementTests(unittest.IsolatedAsyncioTestCase):
    async def test_finalized_nft_evidence_transitions_awaiting_deposit_once(self):
        seller, escrow, nft = address("1"), address("2"), address("3")
        evidence = {
            "trace_is_finalized": True,
            "deal_match_status": "matched",
            "matched_deal_code": "SD-ABC123",
            "decoded_candidate": {
                "kind": "nft_ownership_assigned",
                "nft_item_address": nft,
                "previous_owner": seller,
                "recipient": escrow,
            },
            "nft_owner_verified": True,
            "transaction_hash": "nft-tx",
            "account": escrow,
        }
        deal = {
            "deal_code": "SD-ABC123",
            "status": "awaiting_nft",
            "nft_address": nft,
            "seller_wallet": seller,
        }
        updated = {**deal, "status": "nft_deposited", "nft_deposit_tx": "nft-tx"}
        connection = FakeConnection(evidence, deal, updated)
        database = Database()
        database.pool = FakePool(connection)

        result = await database.apply_verified_ton_candidate("testnet", escrow, "nft-tx")

        self.assertEqual(result["kind"], "nft_ownership_assigned")
        self.assertEqual(result["deal"]["status"], "nft_deposited")
        self.assertEqual(len(connection.executed), 2)

    async def test_finalized_exact_payment_transitions_to_paid(self):
        buyer, escrow = address("4"), address("5")
        evidence = {
            "trace_is_finalized": True,
            "deal_match_status": "matched",
            "matched_deal_code": "SD-ABC123",
            "decoded_candidate": {
                "kind": "native_ton_transfer",
                "sender": buyer,
                "recipient": escrow,
                "amount_nano": "10150000000",
            },
            "nft_owner_verified": False,
            "transaction_hash": "payment-tx",
            "account": escrow,
        }
        deal = {
            "deal_code": "SD-ABC123",
            "status": "nft_deposited",
            "buyer_wallet": buyer,
            "total_buyer_ton": "10.15",
        }
        updated = {**deal, "status": "paid", "payment_tx": "payment-tx", "payout_state": "pending"}
        connection = FakeConnection(evidence, deal, updated)
        database = Database()
        database.pool = FakePool(connection)

        result = await database.apply_verified_ton_candidate("testnet", escrow, "payment-tx")

        self.assertEqual(result["kind"], "native_ton_transfer")
        self.assertEqual(result["deal"]["status"], "paid")
        self.assertEqual(len(connection.executed), 2)


    async def test_exact_payment_amount_mismatch_does_not_advance_deal(self):
        buyer, escrow = address("4"), address("5")
        evidence = {
            "trace_is_finalized": True,
            "deal_match_status": "matched",
            "matched_deal_code": "SD-ABC123",
            "decoded_candidate": {
                "kind": "native_ton_transfer",
                "sender": buyer,
                "recipient": escrow,
                "amount_nano": "10149999999",
            },
            "nft_owner_verified": False,
            "transaction_hash": "underpaid-tx",
            "account": escrow,
        }
        deal = {
            "deal_code": "SD-ABC123",
            "status": "nft_deposited",
            "buyer_wallet": buyer,
            "total_buyer_ton": "10.15",
        }
        connection = FakeConnection(evidence, deal, None)
        database = Database()
        database.pool = FakePool(connection)

        result = await database.apply_verified_ton_candidate("testnet", escrow, "underpaid-tx")

        self.assertIsNone(result)
        self.assertEqual(connection.executed, [])

    async def test_duplicate_transaction_hash_is_not_applied_twice(self):
        buyer, escrow = address("4"), address("5")
        evidence = {
            "trace_is_finalized": True,
            "deal_match_status": "matched",
            "matched_deal_code": "SD-ABC123",
            "decoded_candidate": {
                "kind": "native_ton_transfer",
                "sender": buyer,
                "recipient": escrow,
                "amount_nano": "10150000000",
            },
            "nft_owner_verified": False,
            "transaction_hash": "already-used-tx",
            "account": escrow,
        }
        deal = {
            "deal_code": "SD-ABC123",
            "status": "nft_deposited",
            "buyer_wallet": buyer,
            "total_buyer_ton": "10.15",
        }
        connection = FakeConnection(evidence, deal, None, existing_tx=1)
        database = Database()
        database.pool = FakePool(connection)

        result = await database.apply_verified_ton_candidate("testnet", escrow, "already-used-tx")

        self.assertIsNone(result)
        self.assertEqual(connection.executed, [])

    async def test_unfinalized_or_unmatched_evidence_has_no_side_effects(self):
        evidence = {
            "trace_is_finalized": False,
            "deal_match_status": "matched",
            "matched_deal_code": "SD-ABC123",
        }
        connection = FakeConnection(evidence, None, None)
        database = Database()
        database.pool = FakePool(connection)

        result = await database.apply_verified_ton_candidate("testnet", address("6"), "pending-tx")

        self.assertIsNone(result)
        self.assertEqual(connection.executed, [])


if __name__ == "__main__":
    unittest.main()
