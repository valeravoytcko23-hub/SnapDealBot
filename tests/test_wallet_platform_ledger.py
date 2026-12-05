import unittest
from contextlib import asynccontextmanager
from decimal import Decimal
from unittest.mock import patch

from app.database import Database


class _FakeConnection:
    def __init__(self):
        self.executed = []
        self.fetchrow_calls = 0

    @asynccontextmanager
    async def transaction(self):
        yield

    async def fetchrow(self, query, *args):
        if "SELECT * FROM deals" in query:
            self.fetchrow_calls += 1
            if self.fetchrow_calls == 1:
                return {
                    "deal_code": "SDTEST01",
                    "status": "paid",
                    "payment_source": "wallet",
                    "payout_state": "nft_sent",
                    "buyer_id": 10,
                    "seller_id": 20,
                    "total_buyer_ton": Decimal("1.2"),
                    "price_ton": Decimal("1"),
                    "fee_ton": Decimal("0.1"),
                    "gas_reserve_ton": Decimal("0.1"),
                }
            return {"deal_code": "SDTEST01", "status": "completed"}

        if "UPDATE deals SET status='completed'" in query:
            return {"deal_code": "SDTEST01", "status": "completed"}
        raise AssertionError(f"Unexpected fetchrow query: {query}")

    async def fetchval(self, query, *args):
        if "SELECT referred_by FROM users" in query:
            return {10: 30, 20: 40}[args[0]]
        if "INSERT INTO referral_rewards" in query:
            return 1
        raise AssertionError(f"Unexpected fetchval query: {query}")

    async def execute(self, query, *args):
        self.executed.append((query, args))
        return "UPDATE 1"


class _FakePool:
    def __init__(self, conn):
        self.conn = conn

    @asynccontextmanager
    async def acquire(self):
        yield self.conn


class WalletPlatformLedgerTests(unittest.IsolatedAsyncioTestCase):
    async def test_referral_rewards_write_matching_platform_debit_entries(self):
        conn = _FakeConnection()
        database = Database()
        database.pool = _FakePool(conn)

        with patch("app.database.settings.WALLET_REFERRAL_REWARD_PERCENT", Decimal("10")):
            result = await database.settle_wallet_deal("SDTEST01")

        self.assertEqual(result["status"], "completed")
        platform_entries = [
            args for query, args in conn.executed
            if "INSERT INTO wallet_platform_ledger" in query
            and "'referral_reward'" in query
        ]
        self.assertEqual(len(platform_entries), 2)
        self.assertEqual([entry[0] for entry in platform_entries], [Decimal("-0.010000000"), Decimal("-0.010000000")])
        self.assertEqual(
            {entry[2] for entry in platform_entries},
            {
                "platform-referral-reward:10:SDTEST01",
                "platform-referral-reward:20:SDTEST01",
            },
        )


if __name__ == "__main__":
    unittest.main()
