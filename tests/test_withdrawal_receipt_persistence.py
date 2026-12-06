import unittest
from contextlib import asynccontextmanager
from decimal import Decimal

from app.wallet_service import WalletService


class FakeConnection:
    def __init__(self):
        self.queries = []

    @asynccontextmanager
    async def transaction(self):
        yield

    async def fetchrow(self, query, *args):
        self.queries.append((query, args))
        return {
            "id": 42, "user_id": 7, "amount_ton": Decimal("1.25"),
            "destination_wallet": "0:" + "5" * 64, "status": "manual_review",
            "payout_tx": "sender-broadcast-hash",
        }

    async def execute(self, query, *args):
        self.queries.append((query, args))
        return "UPDATE 1"


class FakePool:
    def __init__(self, connection):
        self.connection = connection

    @asynccontextmanager
    async def acquire(self):
        yield self.connection


class WithdrawalReceiptPersistenceTests(unittest.IsolatedAsyncioTestCase):
    async def test_verified_receipt_does_not_overwrite_sender_broadcast_hash(self):
        connection = FakeConnection()
        service = WalletService()
        service.bind(FakePool(connection))

        result = await service.mark_withdrawal_paid(
            42, 77, "recipient-receipt-hash"
        )

        self.assertEqual(result["status"], "paid")
        update = next(
            query for query, _ in connection.queries
            if "UPDATE wallet_withdrawals SET status='paid'" in query
        )
        self.assertIn("payout_tx=COALESCE(NULLIF(payout_tx, ''),$2)", update)
        self.assertIn("payout_receipt_tx=$2", update)


if __name__ == "__main__":
    unittest.main()
