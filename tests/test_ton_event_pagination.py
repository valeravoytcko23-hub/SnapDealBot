import unittest
from decimal import Decimal
from unittest.mock import AsyncMock, patch

from app.ton_service import TonService, validate_finalized_trace


class FakeResponse:
    def __init__(self, payload):
        self.payload = payload

    def raise_for_status(self):
        return None

    def json(self):
        return self.payload


class TonEventPaginationTests(unittest.IsolatedAsyncioTestCase):
    async def test_first_page_starts_from_latest_and_descending(self):
        fake_client = AsyncMock()
        fake_client.__aenter__.return_value = fake_client
        fake_client.__aexit__.return_value = False
        fake_client.get.return_value = FakeResponse({"events": [{"lt": 10}]})

        service = TonService()
        service._escrow_address = "EQtest"
        with patch("app.ton_service.settings.TONAPI_KEY", "test-key"), patch(
            "app.ton_service.httpx.AsyncClient", return_value=fake_client
        ):
            events = await service.fetch_escrow_events(limit=500)

        self.assertEqual(events, [{"lt": 10}])
        self.assertEqual(fake_client.get.await_args.kwargs["params"], {
            "limit": 100,
            "sort_order": "desc",
        })

    async def test_incremental_page_uses_after_lt_and_ascending(self):
        fake_client = AsyncMock()
        fake_client.__aenter__.return_value = fake_client
        fake_client.__aexit__.return_value = False
        fake_client.get.return_value = FakeResponse({"events": [{"lt": 11}]})

        service = TonService()
        service._escrow_address = "EQtest"
        with patch("app.ton_service.settings.TONAPI_KEY", "test-key"), patch(
            "app.ton_service.httpx.AsyncClient", return_value=fake_client
        ):
            events = await service.fetch_escrow_events(after_lt=10)

        self.assertEqual(events, [{"lt": 11}])
        self.assertEqual(fake_client.get.await_args.kwargs["params"], {
            "limit": 100,
            "after_lt": 10,
            "sort_order": "asc",
        })




class RawTonTransactionDecoderTests(unittest.TestCase):
    def setUp(self):
        self.transaction = {
            "hash": "ABCDEF",
            "lt": "12345",
            "transaction_type": "TransOrd",
            "success": True,
            "aborted": False,
            "raw": "boc",
            "compute_phase": {"success": True},
            "action_phase": {"success": True},
            "in_msg": {
                "msg_type": "int_msg",
                "bounced": False,
                "source": "0:" + "1" * 64,
                "destination": "0:" + "2" * 64,
                "value": "1500000000",
                "op_code": "0x00000000",
                "decoded_body": {"text": "SDW-0123456789ABCDEF"},
            },
        }

    def test_extracts_plain_ton_transfer_using_integer_nano_amount(self):
        from app.ton_service import extract_native_ton_transfer_candidate

        candidate = extract_native_ton_transfer_candidate(
            self.transaction, "0:" + "2" * 64
        )
        self.assertIsNotNone(candidate)
        self.assertEqual(candidate["amount_nano"], Decimal("1500000000"))
        self.assertEqual(candidate["comment"], "SDW-0123456789ABCDEF")
        self.assertEqual(candidate["lt"], 12345)

    def test_rejects_bounced_or_failed_transaction(self):
        from app.ton_service import extract_native_ton_transfer_candidate

        for field, value in (("bounced", True), ("success", False), ("aborted", True)):
            tx = {**self.transaction, "in_msg": dict(self.transaction["in_msg"])}
            if field == "bounced":
                tx["in_msg"]["bounced"] = value
            else:
                tx[field] = value
            self.assertIsNone(
                extract_native_ton_transfer_candidate(tx, "0:" + "2" * 64)
            )

    def test_rejects_unknown_or_incomplete_message_body(self):
        from app.ton_service import extract_native_ton_transfer_candidate

        tx = {**self.transaction, "in_msg": dict(self.transaction["in_msg"])}
        tx["in_msg"]["op_code"] = "0x12345678"
        self.assertIsNone(
            extract_native_ton_transfer_candidate(tx, "0:" + "2" * 64)
        )
        tx["in_msg"]["op_code"] = "0x00000000"
        tx["in_msg"]["decoded_body"] = {}
        self.assertIsNone(
            extract_native_ton_transfer_candidate(tx, "0:" + "2" * 64)
        )

    def test_decodes_documented_tonapi_text_message_shape(self):
        import base64
        from app.ton_service import extract_native_ton_transfer_candidate

        comment = "SDW-0123456789ABCDEF"
        transaction = {
            "hash": "mcHdqltDAB8ODQHqtedtYQIS6MQL7x4ut+nf9tXWGqg=",
            "lt": "12346",
            "type": "TransOrd",
            "success": True,
            "aborted": False,
            "raw": "te6ccgEBAQEAAgAAAA==",
            "in_msg": {
                "bounced": False,
                "source": "0:" + "1" * 64,
                "destination": "0:" + "2" * 64,
                "value": "1500000000",
                "msg_data": {
                    "@type": "msg.dataText",
                    "text": base64.b64encode(comment.encode()).decode(),
                },
            },
        }

        candidate = extract_native_ton_transfer_candidate(
            transaction, "0:" + "2" * 64
        )
        self.assertIsNotNone(candidate)
        self.assertEqual(candidate["comment"], comment)
        self.assertEqual(candidate["transaction_hash"], transaction["hash"])
        self.assertEqual(candidate["amount_nano"], Decimal("1500000000"))

    def test_documented_tonapi_shape_still_fails_closed_on_decode_error(self):
        from app.ton_service import extract_native_ton_transfer_candidate

        transaction = {
            "hash": "A" * 64,
            "lt": "12347",
            "type": "TransOrd",
            "success": True,
            "aborted": False,
            "raw": "boc",
            "in_msg": {
                "bounced": False,
                "source": "0:" + "1" * 64,
                "destination": "0:" + "2" * 64,
                "value": "1500000000",
                "message": "SDW-0123456789ABCDEF",
                "message_decode_error": "decode failed",
                "op_code": "0x00000000",
            },
        }
        self.assertIsNone(
            extract_native_ton_transfer_candidate(transaction, "0:" + "2" * 64)
        )




class LowLevelInboxIngestionTests(unittest.IsolatedAsyncioTestCase):
    async def test_ingestion_persists_candidate_and_processes_finalized_wallet_deposit(self):
        from app import worker

        transaction = {
            "hash": "ABCDEF",
            "lt": "12",
            "transaction_type": "TransOrd",
            "success": True,
            "aborted": False,
            "raw": "boc",
            "compute_phase": {"success": True},
            "action_phase": {"success": True},
            "in_msg": {
                "msg_type": "int_msg", "bounced": False,
                "source": "0:" + "1" * 64,
                "destination": "0:" + "2" * 64,
                "value": "1000000000", "op_code": "0x00000000",
                "decoded_body": {"text": "SDW-0123456789ABCDEF"},
            },
        }
        with patch.object(worker.ton_service, "_escrow_address", "0:" + "2" * 64), \
             patch.object(worker.db, "get_ton_transaction_cursor", new=AsyncMock(return_value=None)), \
             patch.object(worker.ton_service, "fetch_escrow_transactions", new=AsyncMock(return_value=[transaction])), \
             patch.object(worker.db, "store_ton_transaction_candidate", new=AsyncMock(return_value=True)) as store, \
             patch.object(worker.ton_service, "fetch_trace", new=AsyncMock(return_value={
                 "emulated": False,
                 "transaction": {"success": True, "aborted": False, "out_msgs": []},
                 "children": [],
             })), \
             patch.object(worker.db, "attach_ton_trace_evidence", new=AsyncMock()) as trace_evidence, \
             patch.object(worker.db, "review_ton_candidate_deal_match", new=AsyncMock()), \
             patch.object(worker.db, "get_finalized_ton_candidate", new=AsyncMock(return_value={
                 "candidate": {
                     "kind": "native_ton_transfer",
                     "comment": "SDW-0123456789ABCDEF",
                     "sender": "0:" + "1" * 64,
                     "amount_nano": "1000000000",
                 },
                 "trace_is_finalized": True,
             })), \
             patch.object(worker.db, "mark_ton_transaction_ingested", new=AsyncMock()) as checkpoint, \
             patch.object(worker.wallet_service, "credit_deposit", new=AsyncMock(return_value={"status": "credited"})) as credit, \
             patch.object(worker.db, "mark_deal_paid", new=AsyncMock()) as mark_paid:
            await worker.ingest_low_level_ton_transactions()

        store.assert_awaited_once()
        self.assertIsNotNone(store.await_args.args[3])
        trace_evidence.assert_awaited_once()
        checkpoint.assert_awaited_once_with(
            worker.settings.TON_NETWORK.lower(), "0:" + "2" * 64, 12, "ABCDEF"
        )
        credit.assert_awaited_once()
        mark_paid.assert_not_awaited()




    async def test_ingestion_preserves_case_sensitive_base64_transaction_hash(self):
        from app import worker

        transaction = {"hash": "mcHdqltDAB8ODQHqtedtYQIS6MQL7x4ut+nf9tXWGqg=", "lt": "14"}
        trace = {
            "emulated": False,
            "transaction": {"success": True, "aborted": False, "out_msgs": []},
            "children": [],
        }
        with patch.object(worker.ton_service, "_escrow_address", "0:" + "2" * 64), \\
             patch.object(worker.db, "get_ton_transaction_cursor", new=AsyncMock(return_value=13)), \\
             patch.object(worker.ton_service, "fetch_escrow_transactions", new=AsyncMock(return_value=[transaction])), \\
             patch("app.worker.extract_escrow_transaction_candidate", return_value={"kind": "native"}), \\
             patch.object(worker.db, "store_ton_transaction_candidate", new=AsyncMock()), \\
             patch.object(worker.ton_service, "fetch_trace", new=AsyncMock(return_value=trace)) as fetch_trace, \\
             patch.object(worker.db, "attach_ton_trace_evidence", new=AsyncMock()) as attach, \\
             patch.object(worker.db, "review_ton_candidate_deal_match", new=AsyncMock()), \\
             patch.object(worker, "apply_finalized_candidate", new=AsyncMock()), \\
             patch.object(worker.db, "mark_ton_transaction_ingested", new=AsyncMock()) as checkpoint:
            await worker.ingest_low_level_ton_transactions()

        fetch_trace.assert_awaited_once_with("mcHdqltDAB8ODQHqtedtYQIS6MQL7x4ut+nf9tXWGqg=")
        self.assertEqual(attach.await_args.args[2], "mcHdqltDAB8ODQHqtedtYQIS6MQL7x4ut+nf9tXWGqg=")
        checkpoint.assert_awaited_once_with(
            worker.settings.TON_NETWORK.lower(), "0:" + "2" * 64,
            14, "mcHdqltDAB8ODQHqtedtYQIS6MQL7x4ut+nf9tXWGqg=",
        )


    async def test_trace_api_failure_does_not_block_durable_ingestion_cursor(self):
        from app import worker

        transaction = {"hash": "ABCDEF", "lt": "13"}
        with patch.object(worker.ton_service, "_escrow_address", "0:" + "2" * 64), \
             patch.object(worker.db, "get_ton_transaction_cursor", new=AsyncMock(return_value=12)), \
             patch.object(worker.ton_service, "fetch_escrow_transactions", new=AsyncMock(return_value=[transaction])), \
             patch("app.worker.extract_escrow_transaction_candidate", return_value={"kind": "native"}), \
             patch.object(worker.db, "store_ton_transaction_candidate", new=AsyncMock(return_value=True)), \
             patch.object(worker.ton_service, "fetch_trace", new=AsyncMock(side_effect=RuntimeError("provider unavailable"))), \
             patch.object(worker.db, "attach_ton_trace_evidence", new=AsyncMock()) as attach, \
             patch.object(worker.db, "review_ton_candidate_deal_match", new=AsyncMock()), \
             patch.object(worker.db, "get_finalized_ton_candidate", new=AsyncMock(return_value={
                 "candidate": {"kind": "native_ton_transfer"}, "trace_is_finalized": False
             })), \
             patch.object(worker.db, "mark_ton_transaction_ingested", new=AsyncMock()) as checkpoint:
            await worker.ingest_low_level_ton_transactions()

        attach.assert_awaited_once_with(
            worker.settings.TON_NETWORK.lower(), "0:" + "2" * 64,
            "ABCDEF", {}, {"method": "tonapi_trace_structure", "finalized": False},
            False, "trace_lookup_error"
        )
        checkpoint.assert_awaited_once_with(
            worker.settings.TON_NETWORK.lower(), "0:" + "2" * 64, 13, "ABCDEF"
        )




class NftCurrentOwnerEvidenceTests(unittest.IsolatedAsyncioTestCase):
    async def test_persists_owner_match_without_financial_side_effects(self):
        from app import worker

        escrow = "0:" + "2" * 64
        nft = "0:" + "3" * 64
        with patch.object(worker.ton_service, "get_nft_info", new=AsyncMock(
            return_value={"owner_address": escrow}
        )), patch.object(worker.db, "attach_nft_owner_evidence", new=AsyncMock()) as attach, \
             patch.object(worker.db, "review_ton_candidate_deal_match", new=AsyncMock()), \
             patch.object(worker, "apply_finalized_candidate", new=AsyncMock()) as apply, \
             patch.object(worker.wallet_service, "credit_deposit", new=AsyncMock()) as credit:
            await worker.verify_nft_candidate_owner(
                worker.settings.TON_NETWORK.lower(), escrow, "nfttx", nft, escrow
            )

        attach.assert_awaited_once_with(
            worker.settings.TON_NETWORK.lower(), escrow, "nfttx",
            escrow, True, "escrow_is_current_owner"
        )
        credit.assert_not_awaited()
        apply.assert_awaited_once()

    async def test_records_non_escrow_owner_as_unverified(self):
        from app import worker

        escrow = "0:" + "2" * 64
        seller = "0:" + "1" * 64
        with patch.object(worker.ton_service, "get_nft_info", new=AsyncMock(
            return_value={"owner_address": seller}
        )), patch.object(worker.db, "attach_nft_owner_evidence", new=AsyncMock()) as attach, \
             patch.object(worker.db, "review_ton_candidate_deal_match", new=AsyncMock()), \
             patch.object(worker, "apply_finalized_candidate", new=AsyncMock()) as apply:
            await worker.verify_nft_candidate_owner(
                worker.settings.TON_NETWORK.lower(), escrow, "nfttx", "0:" + "3" * 64, escrow
            )

        self.assertEqual(attach.await_args.args[-2:], (False, "nft_not_owned_by_escrow"))
        apply.assert_awaited_once()


class RawNftNotificationDecoderTests(unittest.TestCase):
    def test_extracts_only_structurally_complete_ownership_notification(self):
        from app.ton_service import extract_nft_ownership_notification_candidate

        tx = {
            "hash": "NFTTX",
            "lt": "99",
            "transaction_type": "TransOrd",
            "success": True,
            "aborted": False,
            "raw": "boc",
            "compute_phase": {"success": True},
            "action_phase": {"success": True},
            "in_msg": {
                "msg_type": "int_msg",
                "bounced": False,
                "source": "0:" + "3" * 64,
                "destination": "0:" + "2" * 64,
                "op_code": "0x05138d91",
                "decoded_body": {"prev_owner": "0:" + "1" * 64},
            },
        }
        candidate = extract_nft_ownership_notification_candidate(
            tx, "0:" + "2" * 64
        )
        self.assertIsNotNone(candidate)
        self.assertEqual(candidate["kind"], "nft_ownership_assigned")
        self.assertEqual(candidate["nft_item_address"], "0:" + "3" * 64)

        tx["in_msg"]["decoded_body"] = {}
        self.assertIsNone(
            extract_nft_ownership_notification_candidate(tx, "0:" + "2" * 64)
        )




class TonHashNormalizationTests(unittest.TestCase):
    def test_hex_hashes_are_lowercased_but_base64_hashes_preserve_case(self):
        from app.ton_service import normalize_ton_hash

        self.assertEqual(normalize_ton_hash("A1B2C3D4" * 8), "a1b2c3d4" * 8)
        self.assertEqual(normalize_ton_hash("0x" + "A1B2C3D4" * 8), "a1b2c3d4" * 8)
        self.assertEqual(
            normalize_ton_hash("mcHdqltDAB8ODQHqtedtYQIS6MQL7x4ut+nf9tXWGqg="),
            "mcHdqltDAB8ODQHqtedtYQIS6MQL7x4ut+nf9tXWGqg=",
        )
        self.assertEqual(normalize_ton_hash(None), "")

    def test_base64_message_hash_linkage_is_case_sensitive(self):
        message_hash = "mcHdqltDAB8ODQHqtedtYQIS6MQL7x4ut+nf9tXWGqg="
        trace = {
            "emulated": False,
            "transaction": {
                "success": True, "aborted": False,
                "out_msgs": [{"msg_type": "int_msg", "hash": message_hash, "bounced": False}],
            },
            "children": [{
                "emulated": False,
                "transaction": {
                    "success": True, "aborted": False,
                    "in_msg": {"hash": message_hash},
                    "out_msgs": [],
                },
                "children": [],
            }],
        }
        self.assertEqual(validate_finalized_trace(trace), (True, "finalized"))
        trace["children"][0]["transaction"]["in_msg"]["hash"] = message_hash.swapcase()
        self.assertEqual(
            validate_finalized_trace(trace),
            (False, "trace_has_pending_internal_messages"),
        )


class TraceFinalityValidationTests(unittest.TestCase):
    def setUp(self):
        self.trace = {
            "emulated": False,
            "transaction": {
                "success": True, "aborted": False,
                "out_msgs": [{"msg_type": "ext_out_msg"}],
            },
            "children": [
                {
                    "emulated": False,
                    "transaction": {
                        "success": True, "aborted": False,
                        "out_msgs": [],
                    },
                    "children": [],
                }
            ],
        }

    def test_accepts_finalized_non_emulated_trace_tree(self):
        from app.ton_service import validate_finalized_trace

        self.assertEqual(validate_finalized_trace(self.trace), (True, "finalized"))

    def test_rejects_emulated_failed_and_incomplete_traces(self):
        from app.ton_service import validate_finalized_trace

        self.assertFalse(validate_finalized_trace({**self.trace, "emulated": True})[0])
        failed = {
            **self.trace,
            "children": [{
                "emulated": False,
                "transaction": {"success": False, "aborted": True, "out_msgs": []},
                "children": [],
            }],
        }
        self.assertFalse(validate_finalized_trace(failed)[0])
        missing_out_msgs = {
            **self.trace,
            "transaction": {"success": True, "aborted": False},
        }
        self.assertEqual(
            validate_finalized_trace(missing_out_msgs),
            (False, "trace_structure_incomplete"),
        )

    def test_rejects_unresolved_internal_messages_at_any_depth(self):
        from app.ton_service import validate_finalized_trace

        pending_root = {
            **self.trace,
            "transaction": {
                "success": True, "aborted": False,
                "out_msgs": [{"msg_type": "int_msg"}],
            },
        }
        self.assertEqual(
            validate_finalized_trace(pending_root),
            (False, "trace_has_pending_internal_messages"),
        )
        pending_child = {
            **self.trace,
            "children": [{
                "emulated": False,
                "transaction": {
                    "success": True, "aborted": False,
                    "out_msgs": [{"msg_type": "int_msg"}],
                },
                "children": [],
            }],
        }
        self.assertEqual(
            validate_finalized_trace(pending_child),
            (False, "trace_has_pending_internal_messages"),
        )


class PendingTraceRefreshTests(unittest.IsolatedAsyncioTestCase):
    async def test_refreshes_unfinalized_trace_evidence(self):
        from app import worker

        trace = {
            "emulated": False,
            "transaction": {"success": True, "aborted": False, "out_msgs": []},
            "children": [],
        }
        evidence = {"method": "tonapi_trace_structure", "finalized": True}
        with patch.object(worker.ton_service, "_escrow_address", "0:" + "2" * 64), \
             patch.object(worker.db, "get_ton_candidates_needing_trace_refresh", new=AsyncMock(
                 return_value=[{"transaction_hash": "abc123"}]
             )) as pending, \
             patch.object(worker.ton_service, "fetch_trace", new=AsyncMock(return_value=trace)), \
             patch.object(worker.db, "attach_ton_trace_evidence", new=AsyncMock()) as attach, \
             patch.object(worker.db, "review_ton_candidate_deal_match", new=AsyncMock()), \
             patch.object(worker, "apply_finalized_candidate", new=AsyncMock()) as apply:
            await worker.refresh_pending_ton_trace_evidence()

        pending.assert_awaited_once()
        apply.assert_awaited_once()
        attach.assert_awaited_once_with(
            worker.settings.TON_NETWORK.lower(), "0:" + "2" * 64,
            "abc123", trace, evidence, True, "finalized"
        )


class ReviewOnlyDealMatchingTests(unittest.IsolatedAsyncioTestCase):
    class FakeTransaction:
        async def __aenter__(self):
            return self
        async def __aexit__(self, exc_type, exc, tb):
            return False

    class FakeConnection:
        def __init__(self, inbox_row, deal=None, deals=None):
            self.inbox_row = inbox_row
            self.deal = deal
            self.deals = deals or []
            self.executed = []

        def transaction(self):
            return ReviewOnlyDealMatchingTests.FakeTransaction()

        async def fetchrow(self, query, *args):
            if "SELECT decoded_candidate" in query:
                return self.inbox_row
            if "SELECT * FROM deals WHERE deal_code" in query:
                return self.deal
            raise AssertionError("Unexpected fetchrow query")

        async def fetch(self, query, *args):
            return self.deals

        async def execute(self, query, *args):
            self.executed.append((query, args))
            return "UPDATE 1"

    class FakeAcquire:
        def __init__(self, connection):
            self.connection = connection
        async def __aenter__(self):
            return self.connection
        async def __aexit__(self, exc_type, exc, tb):
            return False

    class FakePool:
        def __init__(self, connection):
            self.connection = connection
        def acquire(self):
            return ReviewOnlyDealMatchingTests.FakeAcquire(self.connection)

    async def test_native_payment_requires_exact_buyer_amount_and_code(self):
        from app.database import Database

        buyer = "0:" + "1" * 64
        escrow = "0:" + "2" * 64
        deal = {
            "deal_code": "SD-ABC123",
            "status": "nft_deposited",
            "buyer_wallet": buyer,
            "total_buyer_ton": Decimal("10.1500"),
        }
        candidate = {
            "kind": "native_ton_transfer",
            "comment": "SD-ABC123",
            "sender": buyer,
            "recipient": escrow,
            "amount_nano": "10150000000",
        }
        connection = self.FakeConnection(
            {"decoded_candidate": candidate, "trace_is_finalized": True, "nft_owner_verified": False},
            deal=deal,
        )
        database = Database()
        database.pool = self.FakePool(connection)

        result = await database.review_ton_candidate_deal_match("testnet", escrow, "txhash")

        self.assertEqual(result["deal_match_status"], "matched")
        self.assertEqual(result["matched_deal_code"], "SD-ABC123")
        self.assertIn("UPDATE ton_transaction_inbox", connection.executed[-1][0])

    async def test_native_payment_amount_mismatch_is_manual_review(self):
        from app.database import Database

        buyer = "0:" + "1" * 64
        escrow = "0:" + "2" * 64
        deal = {
            "deal_code": "SD-ABC123",
            "status": "nft_deposited",
            "buyer_wallet": buyer,
            "total_buyer_ton": Decimal("10.1500"),
        }
        candidate = {
            "kind": "native_ton_transfer",
            "comment": "SD-ABC123",
            "sender": buyer,
            "recipient": escrow,
            "amount_nano": "10149999999",
        }
        connection = self.FakeConnection(
            {"decoded_candidate": candidate, "trace_is_finalized": True, "nft_owner_verified": False},
            deal=deal,
        )
        database = Database()
        database.pool = self.FakePool(connection)

        result = await database.review_ton_candidate_deal_match("testnet", escrow, "txhash")

        self.assertEqual(result["deal_match_status"], "manual_review")
        self.assertEqual(result["deal_match_reason"], "exact_amount_mismatch")

    async def test_nft_candidate_requires_escrow_owner_and_seller_match(self):
        from app.database import Database

        seller = "0:" + "1" * 64
        nft = "0:" + "3" * 64
        escrow = "0:" + "2" * 64
        deal = {
            "deal_code": "SD-ABC123",
            "status": "awaiting_nft",
            "nft_address": nft,
            "seller_wallet": seller,
        }
        candidate = {
            "kind": "nft_ownership_assigned",
            "nft_item_address": nft,
            "previous_owner": seller,
        }
        connection = self.FakeConnection(
            {"decoded_candidate": candidate, "trace_is_finalized": True, "nft_owner_verified": True},
            deals=[deal],
        )
        database = Database()
        database.pool = self.FakePool(connection)

        result = await database.review_ton_candidate_deal_match("testnet", escrow, "nfttx")

        self.assertEqual(result["deal_match_status"], "matched")
        self.assertEqual(result["matched_deal_code"], "SD-ABC123")

    async def test_unfinalized_trace_keeps_candidate_pending(self):
        from app.database import Database

        escrow = "0:" + "2" * 64
        candidate = {"kind": "native_ton_transfer", "comment": "SD-ABC123"}
        connection = self.FakeConnection(
            {"decoded_candidate": candidate, "trace_is_finalized": False, "nft_owner_verified": False}
        )
        database = Database()
        database.pool = self.FakePool(connection)

        result = await database.review_ton_candidate_deal_match("testnet", escrow, "txhash")

        self.assertEqual(result["deal_match_status"], "pending")
        self.assertEqual(result["deal_match_reason"], "trace_not_finalized")



class FinalizedTraceAndPayoutReceiptTests(unittest.IsolatedAsyncioTestCase):
    def test_internal_message_is_resolved_by_matching_child_transaction(self):
        trace = {
            "emulated": False,
            "transaction": {
                "success": True, "aborted": False,
                "out_msgs": [{"msg_type": "int_msg", "hash": "msg-1", "bounced": False}],
            },
            "children": [{
                "emulated": False,
                "transaction": {
                    "success": True, "aborted": False,
                    "in_msg": {"hash": "msg-1"},
                    "out_msgs": [],
                },
                "children": [],
            }],
        }
        self.assertEqual(validate_finalized_trace(trace), (True, "finalized"))

    def test_unmatched_internal_message_is_not_finalized(self):
        trace = {
            "emulated": False,
            "transaction": {
                "success": True, "aborted": False,
                "out_msgs": [{"msg_type": "int_msg", "hash": "msg-pending", "bounced": False}],
            },
            "children": [],
        }
        self.assertEqual(
            validate_finalized_trace(trace),
            (False, "trace_has_pending_internal_messages"),
        )

    async def test_payout_receipt_requires_exact_sender_amount_and_comment(self):
        service = TonService()
        destination = "0:" + "2" * 64
        escrow = "0:" + "1" * 64
        transaction = {
            "success": True, "aborted": False, "transaction_type": "TransOrd",
            "raw": "boc", "hash": "seller-receipt", "lt": 123,
            "in_msg": {
                "msg_type": "int_msg", "bounced": False,
                "source": escrow, "destination": destination,
                "op_code": "0x00000000", "value": "10000000000",
                "decoded_body": {"text": "SnapDeal SD-ABC123 payout"},
            },
            "compute_phase": {"success": True},
            "action_phase": {"success": True},
        }
        trace = {
            "emulated": False,
            "transaction": {"success": True, "aborted": False, "out_msgs": []},
            "children": [],
        }
        with patch.object(service, "fetch_account_transactions", new=AsyncMock(return_value=[transaction])), \
             patch.object(service, "fetch_trace", new=AsyncMock(return_value=trace)) as fetch_trace:
            result = await service.verify_ton_transfer_received(
                destination, Decimal("10"), "SnapDeal SD-ABC123 payout",
                expected_sender=escrow, attempts=1,
            )
        self.assertEqual(result, "seller-receipt")
        fetch_trace.assert_awaited_once_with("seller-receipt")

if __name__ == "__main__":
    unittest.main()
