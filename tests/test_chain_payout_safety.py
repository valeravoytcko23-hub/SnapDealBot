from contextlib import asynccontextmanager

import pytest

from app.database import Database


class FakeConnection:
    def __init__(self, fetchrow_result=None):
        self.fetchrow_result = fetchrow_result
        self.queries = []
        self.executions = []

    @asynccontextmanager
    async def transaction(self):
        yield

    async def fetchrow(self, query, *args):
        self.queries.append((query, args))
        return self.fetchrow_result

    async def execute(self, query, *args):
        self.executions.append((query, args))


class FakePool:
    def __init__(self, connection):
        self.connection = connection

    @asynccontextmanager
    async def acquire(self):
        yield self.connection


@pytest.mark.asyncio
async def test_chain_payout_steps_require_strict_order(monkeypatch):
    conn = FakeConnection(fetchrow_result=None)
    db = Database()
    db.pool = FakePool(conn)

    with pytest.raises(RuntimeError, match="unexpected payout state"):
        await db.record_chain_payout_step("SD-ABC123", "seller", "seller-tx")

    query, args = conn.queries[0]
    assert "payout_state = $4 RETURNING deal_code" in query
    assert args == ("SD-ABC123", "seller-tx", "seller_paid", "nft_sent")


@pytest.mark.asyncio
async def test_chain_payout_completion_requires_all_persisted_steps():
    conn = FakeConnection(fetchrow_result=None)
    db = Database()
    db.pool = FakePool(conn)

    result = await db.complete_deal_payouts(
        "SD-ABC123", "nft-tx", "seller-tx", "skipped"
    )

    assert result is None
    query, args = conn.queries[0]
    assert "payout_state = 'fee_paid'" in query
    assert "payment_source = 'chain'" in query
    assert "nft_payout_tx = $2" in query
    assert "ton_payout_tx = $3" in query
    assert "fee_payout_tx = $4" in query
    assert args == ("SD-ABC123", "nft-tx", "seller-tx", "skipped")


@pytest.mark.asyncio
async def test_chain_payout_completion_rejects_missing_step_reference():
    conn = FakeConnection()
    db = Database()
    db.pool = FakePool(conn)

    with pytest.raises(ValueError, match="All payout steps"):
        await db.complete_deal_payouts("SD-ABC123", "nft-tx", "", "skipped")

    assert conn.queries == []
