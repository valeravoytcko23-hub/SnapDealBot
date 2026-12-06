import unittest
from contextlib import asynccontextmanager

from app.database import Database


BASE64_HASH = "mcHdqltDAB8ODQHqtedtYQIS6MQL7x4ut+nf9tXWGqg="


class FakeConnection:
    def __init__(self):
        self.calls = []

    def transaction(self):
        @asynccontextmanager
        async def context():
            yield
        return context()

    async def execute(self, query, *args):
        self.calls.append(("execute", query, args))
        return "INSERT 0 1"

    async def fetchrow(self, query, *args):
        self.calls.append(("fetchrow", query, args))
        if "SELECT decoded_candidate, trace_is_finalized" in query:
            return {
                "decoded_candidate": {"kind": "native_ton_transfer"},
                "trace_is_finalized": True,
            }
        return None

    async def fetchval(self, query, *args):
        self.calls.append(("fetchval", query, args))
        return 1


class FakePool:
    def __init__(self, connection):
        self.connection = connection

    @asynccontextmanager
    async def acquire(self):
        yield self.connection


class TonHashStorageTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.connection = FakeConnection()
        self.database = Database()
        self.database.pool = FakePool(self.connection)

    def assert_base64_hash_passed(self, call_index, argument_index):
        self.assertEqual(
            self.connection.calls[call_index][2][argument_index],
            BASE64_HASH,
        )

    async def test_inbox_storage_preserves_base64_hash_case(self):
        inserted = await self.database.store_ton_transaction_candidate(
            "testnet", "escrow",
            {"hash": BASE64_HASH, "lt": "123"},
            {"kind": "native_ton_transfer"},
        )
        self.assertTrue(inserted)
        self.assert_base64_hash_passed(0, 2)

    async def test_trace_and_nft_evidence_updates_preserve_base64_hash_case(self):
        await self.database.attach_ton_trace_evidence(
            "testnet", "escrow", BASE64_HASH, {}, {}, False, "pending"
        )
        await self.database.attach_nft_owner_evidence(
            "testnet", "escrow", BASE64_HASH, None, False, "pending"
        )
        self.assert_base64_hash_passed(0, 2)
        self.assert_base64_hash_passed(1, 2)

    async def test_finalized_candidate_lookup_preserves_base64_hash_case(self):
        result = await self.database.get_finalized_ton_candidate(
            "testnet", "escrow", BASE64_HASH
        )
        self.assertTrue(result["trace_is_finalized"])
        self.assert_base64_hash_passed(0, 2)

    async def test_review_and_apply_queries_preserve_base64_hash_case(self):
        await self.database.review_ton_candidate_deal_match(
            "testnet", "escrow", BASE64_HASH
        )
        await self.database.apply_verified_ton_candidate(
            "testnet", "escrow", BASE64_HASH
        )
        self.assert_base64_hash_passed(0, 2)
        self.assert_base64_hash_passed(2, 2)

    async def test_ingestion_checkpoint_preserves_base64_hash_case(self):
        await self.database.mark_ton_transaction_ingested(
            "testnet", "escrow", 123, BASE64_HASH
        )
        self.assert_base64_hash_passed(0, 2)
        self.assert_base64_hash_passed(1, 3)


if __name__ == "__main__":
    unittest.main()
