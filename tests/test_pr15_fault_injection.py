"""PR #15 fault-injection and read-only TON evidence regression tests.

All TON operations are mocked or decoded from inert JSON fixtures. No signer,
network transaction, production database, or wallet is used by this module.
"""
import unittest
from contextlib import asynccontextmanager
from decimal import Decimal
from unittest.mock import AsyncMock, patch

from app import worker
from app.ton_service import (
    extract_native_ton_transfer_candidate,
    extract_nft_ownership_notification_candidate,
    validate_finalized_trace,
)
from app.wallet_service import WalletService


ESCROW = "0:" + "2" * 64
SELLER = "0:" + "1" * 64
BUYER = "0:" + "3" * 64
NFT = "0:" + "4" * 64


class _Transaction:
    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False


class _ApprovalConnection:
    """Small stateful SQL fake for the two-person approval service method."""

    def __init__(self):
        self.approvals = set()
        self.queries = []

    def transaction(self):
        return _Transaction()

    async def fetchrow(self, query, *args):
        self.queries.append(("fetchrow", query, args))
        if "SELECT id,amount_ton,destination_wallet,status FROM wallet_withdrawals" in query:
            return {
                "id": 42,
                "amount_ton": Decimal("12"),
                "destination_wallet": BUYER,
                "status": "pending_review",
            }
        return None

    async def execute(self, query, *args):
        self.queries.append(("execute", query, args))
        if "INSERT INTO wallet_withdrawal_approvals" in query:
            self.approvals.add((int(args[0]), int(args[1])))
        return "INSERT 0 1"

    async def fetch(self, query, *args):
        self.queries.append(("fetch", query, args))
        return [{"admin_user_id": admin_id} for withdrawal_id, admin_id in sorted(self.approvals) if withdrawal_id == args[0]]


class _Pool:
    def __init__(self, connection):
        self.connection = connection

    @asynccontextmanager
    async def acquire(self):
        yield self.connection


class Pr15FaultInjectionTests(unittest.IsolatedAsyncioTestCase):
    async def test_duplicate_high_level_event_is_skipped_without_reapplying_actions(self):
        event = {
            "event_id": "event-duplicate-001",
            "lt": 123,
            "actions": [{
                "status": "ok",
                "type": "NftItemTransfer",
                "NftItemTransfer": {
                    "recipient": {"address": ESCROW},
                    "sender": {"address": SELLER},
                    "nft": NFT,
                },
            }],
        }
        with patch.object(worker.settings, "TON_HIGH_LEVEL_EVENTS_ENABLED", True), \
             patch.object(worker.settings, "TON_NETWORK", "testnet"), \
             patch.object(worker.ton_service, "_escrow_address", ESCROW), \
             patch.object(worker.db, "get_ton_event_cursor", new=AsyncMock(return_value=100)), \
             patch.object(worker.ton_service, "fetch_escrow_events", new=AsyncMock(return_value=[event])), \
             patch.object(worker.db, "is_ton_event_processed", new=AsyncMock(return_value=True)), \
             patch.object(worker.db, "mark_ton_event_processed", new=AsyncMock()) as mark, \
             patch.object(worker.db, "confirm_nft_deposit", new=AsyncMock()) as confirm:
            await worker.process_blockchain_events()

        confirm.assert_not_awaited()
        mark.assert_awaited_once_with("testnet", ESCROW, "event-duplicate-001", 123)

    async def test_in_progress_event_does_not_advance_checkpoint(self):
        event = {"event_id": "event-open-001", "lt": 124, "in_progress": True, "actions": []}
        with patch.object(worker.settings, "TON_HIGH_LEVEL_EVENTS_ENABLED", True), \
             patch.object(worker.settings, "TON_NETWORK", "testnet"), \
             patch.object(worker.ton_service, "_escrow_address", ESCROW), \
             patch.object(worker.db, "get_ton_event_cursor", new=AsyncMock(return_value=100)), \
             patch.object(worker.ton_service, "fetch_escrow_events", new=AsyncMock(return_value=[event])), \
             patch.object(worker.db, "mark_ton_event_processed", new=AsyncMock()) as mark:
            await worker.process_blockchain_events()
        mark.assert_not_awaited()

    async def test_initial_inbox_scan_starts_at_oldest_transaction_and_pages_forward(self):
        transactions = [
            {"hash": "oldest-fixture-hash", "lt": "100", "success": True, "aborted": False},
            {"hash": "next-fixture-hash", "lt": "200", "success": True, "aborted": False},
        ]
        with patch.object(worker.settings, "TON_NETWORK", "testnet"), \\
             patch.object(worker.ton_service, "_escrow_address", ESCROW), \\
             patch.object(worker.db, "get_ton_transaction_cursor", new=AsyncMock(return_value=None)), \\
             patch.object(worker.ton_service, "fetch_escrow_transactions", new=AsyncMock(return_value=transactions)) as fetch, \\
             patch("app.worker.extract_escrow_transaction_candidate", return_value=None), \\
             patch.object(worker.db, "store_ton_transaction_candidate", new=AsyncMock()), \\
             patch.object(worker.db, "mark_ton_transaction_ingested", new=AsyncMock()) as checkpoint:
            await worker.ingest_low_level_ton_transactions()

        fetch.assert_awaited_once_with(limit=100, after_lt=0)
        self.assertEqual(
            [call.args[2] for call in checkpoint.await_args_list],
            [100, 200],
        )

    async def test_inbox_database_failure_prevents_transaction_cursor_advance(self):
        transaction = {"hash": "fixture-hash", "lt": "125", "success": True, "aborted": False}
        with patch.object(worker.settings, "TON_NETWORK", "testnet"), \
             patch.object(worker.ton_service, "_escrow_address", ESCROW), \
             patch.object(worker.db, "get_ton_transaction_cursor", new=AsyncMock(return_value=None)), \
             patch.object(worker.ton_service, "fetch_escrow_transactions", new=AsyncMock(return_value=[transaction])), \
             patch("app.worker.extract_escrow_transaction_candidate", return_value=None), \
             patch.object(worker.db, "store_ton_transaction_candidate", new=AsyncMock(side_effect=RuntimeError("simulated PostgreSQL outage"))), \
             patch.object(worker.db, "mark_ton_transaction_ingested", new=AsyncMock()) as checkpoint:
            with self.assertRaisesRegex(RuntimeError, "PostgreSQL outage"):
                await worker.ingest_low_level_ton_transactions()
        checkpoint.assert_not_awaited()

    async def test_tonapi_native_transfer_fixture_rejects_failed_bounced_and_external_messages(self):
        import base64

        comment = "SDW-0123456789ABCDEF"
        fixture = {
            "hash": "mcHdqltDAB8ODQHqtedtYQIS6MQL7x4ut+nf9tXWGqg=",
            "lt": "9001",
            "type": "TransOrd",
            "raw": "te6ccgEBAQEAAgAAAA==",
            "success": True,
            "aborted": False,
            "in_msg": {
                "bounced": False,
                "source": SELLER,
                "destination": ESCROW,
                "value": "2500000000",
                "msg_data": {
                    "@type": "msg.dataText",
                    "text": base64.b64encode(comment.encode()).decode(),
                },
            },
        }
        candidate = extract_native_ton_transfer_candidate(fixture, ESCROW)
        self.assertIsNotNone(candidate)
        self.assertEqual(candidate["amount_nano"], Decimal("2500000000"))
        self.assertEqual(candidate["comment"], "SDW-0123456789ABCDEF")

        for mutate in (
            lambda tx: tx.update({"success": False}),
            lambda tx: tx.update({"aborted": True}),
            lambda tx: tx["in_msg"].update({"bounced": True}),
            lambda tx: tx["in_msg"].update({"msg_type": "ext_in_msg"}),
            lambda tx: tx["in_msg"].update({"destination": SELLER}),
        ):
            tx = {
                **fixture,
                "in_msg": dict(fixture["in_msg"]),
            }
            mutate(tx)
            self.assertIsNone(extract_native_ton_transfer_candidate(tx, ESCROW))

    async def test_tep62_fixture_requires_ownership_assigned_opcode_and_previous_owner(self):
        fixture = {
            "hash": "nftFixtureHash",
            "lt": 9002,
            "type": "TransOrd",
            "raw": "fixture-boc",
            "success": True,
            "aborted": False,
            "compute_phase": {"success": True},
            "action_phase": {"success": True},
            "in_msg": {
                "msg_type": "int_msg",
                "bounced": False,
                "source": NFT,
                "destination": ESCROW,
                "op_code": "0x05138d91",
                "decoded_body": {"prev_owner": SELLER},
            },
        }
        with patch("app.ton_service.addresses_equal", return_value=True):
            candidate = extract_nft_ownership_notification_candidate(fixture, ESCROW)
        self.assertEqual(candidate["nft_item_address"], NFT)
        self.assertEqual(candidate["previous_owner"], SELLER)
        self.assertEqual(candidate["recipient"], ESCROW)

        bad_opcode = {**fixture, "in_msg": {**fixture["in_msg"], "op_code": "0x00000000"}}
        bad_body = {**fixture, "in_msg": {**fixture["in_msg"], "decoded_body": {}}}
        with patch("app.ton_service.addresses_equal", return_value=True):
            self.assertIsNone(extract_nft_ownership_notification_candidate(bad_opcode, ESCROW))
            self.assertIsNone(extract_nft_ownership_notification_candidate(bad_body, ESCROW))

    async def test_trace_rejects_failed_bounced_and_unresolved_internal_messages(self):
        base = {
            "emulated": False,
            "transaction": {
                "success": True,
                "aborted": False,
                "out_msgs": [{"msg_type": "int_msg", "hash": "message-1", "bounced": False}],
            },
            "children": [{
                "emulated": False,
                "transaction": {
                    "success": True,
                    "aborted": False,
                    "in_msg": {"hash": "message-1"},
                    "out_msgs": [],
                },
                "children": [],
            }],
        }
        self.assertEqual(validate_finalized_trace(base), (True, "finalized"))

        unresolved = {**base, "children": []}
        self.assertEqual(validate_finalized_trace(unresolved), (False, "trace_has_pending_internal_messages"))

        bounced = {
            **base,
            "transaction": {
                **base["transaction"],
                "out_msgs": [{"msg_type": "int_msg", "hash": "message-1", "bounced": True}],
            },
        }
        self.assertEqual(validate_finalized_trace(bounced), (False, "trace_contains_bounced_internal_message"))

        failed_child = {
            **base,
            "children": [{
                **base["children"][0],
                "transaction": {**base["children"][0]["transaction"], "success": False},
            }],
        }
        self.assertEqual(validate_finalized_trace(failed_child), (False, "trace_contains_failed_or_incomplete_transaction"))

    async def test_high_value_withdrawal_needs_two_distinct_admins_and_repeated_first_admin_does_not_count_twice(self):
        connection = _ApprovalConnection()
        service = WalletService()
        service.bind(_Pool(connection))

        with patch("app.wallet_service.settings.HIGH_VALUE_WITHDRAWAL_THRESHOLD_TON", Decimal("10")):
            first = await service.approve_withdrawal(42, 77, "first approval")
            repeated = await service.approve_withdrawal(42, 77, "same admin replay")
            second = await service.approve_withdrawal(42, 88, "second approval")

        self.assertEqual(first["status"], "awaiting_second_approval")
        self.assertEqual(repeated["status"], "awaiting_second_approval")
        self.assertEqual(repeated["approvals"], 1)
        self.assertEqual(second["status"], "approved")
        self.assertEqual(second["approvals"], 2)
        self.assertIn((42, 77), connection.approvals)
        self.assertIn((42, 88), connection.approvals)
