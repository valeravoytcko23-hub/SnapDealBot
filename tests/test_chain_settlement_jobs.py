import unittest
from decimal import Decimal
from unittest.mock import AsyncMock, patch

from app import worker


class ChainPayoutWorkerTests(unittest.IsolatedAsyncioTestCase):
    async def test_chain_payout_waits_for_seller_and_fee_receipts(self):
        from app.ton_service import TonService

        service = TonService()
        service._escrow_address = "0:" + "1" * 64
        deal = {
            "deal_code": "SD-ABC123",
            "nft_address": "0:" + "2" * 64,
            "buyer_wallet": "0:" + "3" * 64,
            "seller_wallet": "0:" + "4" * 64,
            "price_ton": "10",
            "fee_ton": "0.5",
        }
        on_step = AsyncMock()
        on_receipt = AsyncMock()
        with patch.object(service, "transfer_nft", new=AsyncMock(return_value="nft-send")), \
             patch.object(service, "verify_nft_transfer_received", new=AsyncMock(return_value="nft-receipt")), \
             patch.object(service, "transfer_ton", new=AsyncMock(side_effect=["seller-send", "fee-send"])), \
             patch.object(service, "verify_ton_transfer_received", new=AsyncMock(side_effect=["seller-receipt", "fee-receipt"])) as verify, \
             patch("app.ton_service.settings.FEE_WALLET", "0:" + "5" * 64), \
             patch("app.ton_service.addresses_equal", return_value=True), \
             patch("app.ton_service.asyncio.sleep", new=AsyncMock()):
            result = await service.execute_atomic_payout(deal, on_step=on_step, on_receipt=on_receipt)

        self.assertEqual(result, ("nft-send", "seller-send", "fee-send"))
        self.assertEqual(verify.await_count, 2)
        self.assertEqual(verify.await_args_list[0].args[0], deal["seller_wallet"])
        self.assertEqual(verify.await_args_list[1].args[1], Decimal("0.5"))
        self.assertEqual([call.args[0] for call in on_step.await_args_list], ["nft", "seller", "fee"])
        self.assertEqual([call.args for call in on_receipt.await_args_list], [("nft", "nft-receipt"), ("seller", "seller-receipt"), ("fee", "fee-receipt")])

    async def test_seller_payment_is_paused_until_buyer_owns_nft(self):
        from app.ton_service import TonService

        service = TonService()
        deal = {
            "deal_code": "SD-ABC123",
            "nft_address": "nft",
            "buyer_wallet": "buyer",
            "seller_wallet": "seller",
            "price_ton": "10",
            "fee_ton": "0",
        }
        with patch.object(service, "transfer_nft", new=AsyncMock(return_value="nft-hash")), \
             patch.object(service, "verify_nft_transfer_received", new=AsyncMock(side_effect=RuntimeError("buyer ownership is not confirmed"))), \
             patch.object(service, "transfer_ton", new=AsyncMock()) as ton_send, \
             patch("app.ton_service.addresses_equal", return_value=False), \
             patch("app.ton_service.asyncio.sleep", new=AsyncMock()):
            with self.assertRaisesRegex(RuntimeError, "buyer ownership is not confirmed"):
                await service.execute_atomic_payout(deal)

        ton_send.assert_not_awaited()


    async def test_finalized_wallet_deposit_intent_uses_idempotent_credit_path(self):
        candidate = {
            "kind": "native_ton_transfer",
            "comment": "SDW-0123456789ABCDEF",
            "sender": "sender-wallet",
            "amount_nano": "2000000000",
        }
        credited = {"status": "credited", "user_id": 123}
        with patch.object(worker.db, "get_finalized_ton_candidate", new=AsyncMock(
            return_value={"candidate": candidate, "trace_is_finalized": True}
        )), patch.object(worker.settings, "TON_NETWORK", "testnet"), \
             patch.object(worker.wallet_service, "credit_deposit", new=AsyncMock(return_value=credited)) as credit, \
             patch.object(worker.db, "apply_verified_ton_candidate", new=AsyncMock()) as apply:
            await worker.apply_finalized_candidate("testnet", "escrow", "wallet-deposit-tx")

        credit.assert_awaited_once()
        self.assertEqual(credit.await_args.args[:3], (
            "wallet-deposit-tx", "SDW-0123456789ABCDEF", "sender-wallet"
        ))
        self.assertEqual(credit.await_args.args[3], Decimal("2"))
        self.assertTrue(credit.await_args.kwargs["allow_credit"])
        apply.assert_not_awaited()

    async def test_unfinalized_wallet_deposit_is_not_credited(self):
        candidate = {
            "kind": "native_ton_transfer",
            "comment": "SDW-0123456789ABCDEF",
            "sender": "sender-wallet",
            "amount_nano": "2000000000",
        }
        with patch.object(worker.db, "get_finalized_ton_candidate", new=AsyncMock(
            return_value={"candidate": candidate, "trace_is_finalized": False}
        )), patch.object(worker.wallet_service, "credit_deposit", new=AsyncMock()) as credit:
            await worker.apply_finalized_candidate("testnet", "escrow", "pending-deposit-tx")
        credit.assert_not_awaited()

    async def test_wallet_nft_submission_hash_is_saved_before_owner_check(self):
        deal = {
            "deal_code": "SD-WALLET1",
            "payout_state": "pending",
            "nft_address": "nft",
            "buyer_wallet": "buyer",
        }
        events = []

        async def record_submission(code, tx_hash):
            events.append(("record", code, tx_hash))

        async def verify_nft_transfer_received(*args, **kwargs):
            events.append(("owner_check",))
            return "recipient-receipt-hash"

        with patch.object(worker.settings, "WALLET_CUSTODY_ENABLED", True), \
             patch.object(worker.settings, "PAYOUT_AUTOMATION_ENABLED", True), \
             patch.object(worker.db, "mark_stale_wallet_payouts_for_review", new=AsyncMock()), \
             patch.object(worker.db, "list_wallet_payout_jobs", new=AsyncMock(return_value=[deal])), \
             patch.object(worker.db, "claim_wallet_nft_payout", new=AsyncMock(return_value=deal)), \
             patch.object(worker.db, "record_wallet_nft_submission", new=AsyncMock(side_effect=record_submission)) as record, \
             patch.object(worker.db, "mark_wallet_nft_sent", new=AsyncMock(return_value={**deal, "payout_state": "nft_sent"})) as mark_sent, \
             patch.object(worker.ton_service, "is_nft_owned_by_escrow", new=AsyncMock(return_value=True)), \
             patch.object(worker.ton_service, "transfer_nft", new=AsyncMock(return_value="submitted-nft-hash")), \
             patch.object(worker.ton_service, "verify_nft_transfer_received", new=AsyncMock(side_effect=verify_nft_transfer_received)), \
             patch("app.worker.addresses_equal", return_value=True), \
             patch("app.worker.asyncio.sleep", new=AsyncMock()), \
             patch.object(worker, "notify_deal_users", new=AsyncMock()):
            await worker.process_wallet_payout_jobs()

        record.assert_awaited_once_with("SD-WALLET1", "submitted-nft-hash")
        mark_sent.assert_awaited_once_with("SD-WALLET1", "recipient-receipt-hash")
        self.assertEqual(events, [
            ("record", "SD-WALLET1", "submitted-nft-hash"),
            ("owner_check",),
        ])

    async def test_pending_chain_payout_is_claimed_and_finalized(self):
        deal = {
            "deal_code": "SD-ABC123",
            "buyer_wallet": "buyer",
            "seller_wallet": "seller",
            "nft_address": "nft",
            "price_ton": "10",
            "fee_ton": "0.5",
        }
        completed = {**deal, "status": "completed"}
        with patch.object(worker.settings, "TON_NETWORK", "testnet"), \
             patch.object(worker.settings, "WALLET_CUSTODY_ENABLED", True), \
             patch.object(worker.settings, "PAYOUT_AUTOMATION_ENABLED", True), \
             patch.object(worker.db, "mark_stale_chain_payouts_for_review", new=AsyncMock()) as stale, \
             patch.object(worker.db, "list_chain_payouts_for_review", new=AsyncMock(return_value=[{**deal, "payout_state": "pending"}])), \
             patch.object(worker.db, "claim_chain_payout", new=AsyncMock(return_value=deal)) as claim, \
             patch.object(worker.ton_service, "execute_atomic_payout", new=AsyncMock(return_value=("nft-hash", "ton-hash", "fee-hash"))) as send, \
             patch.object(worker.db, "complete_deal_payouts", new=AsyncMock(return_value=completed)) as finish, \
             patch.object(worker.db, "mark_chain_payout_manual_review", new=AsyncMock()) as review, \
             patch.object(worker, "notify_deal_users", new=AsyncMock()) as notify:
            await worker.process_chain_payout_jobs()

        stale.assert_awaited_once_with(stale_minutes=5)
        claim.assert_awaited_once_with("SD-ABC123")
        send.assert_awaited_once()
        finish.assert_awaited_once_with("SD-ABC123", "nft-hash", "ton-hash", "fee-hash")
        review.assert_not_awaited()
        notify.assert_awaited_once()

    async def test_partial_seller_payout_hash_is_persisted_before_fee_failure(self):
        deal = {
            "deal_code": "SD-PARTIAL1",
            "buyer_wallet": "buyer",
            "seller_wallet": "seller",
            "nft_address": "nft",
            "price_ton": "10",
            "fee_ton": "0.5",
            "payout_state": "pending",
        }
        async def submit_then_fail_fee(claimed, on_step, on_receipt=None):
            await on_step("nft", "nft-submitted")
            await on_step("seller", "seller-submitted")
            raise RuntimeError("fee transfer outcome unknown")

        with patch.object(worker.settings, "TON_NETWORK", "testnet"), \
             patch.object(worker.settings, "WALLET_CUSTODY_ENABLED", True), \
             patch.object(worker.settings, "PAYOUT_AUTOMATION_ENABLED", True), \
             patch.object(worker.db, "mark_stale_chain_payouts_for_review", new=AsyncMock()), \
             patch.object(worker.db, "list_chain_payouts_for_review", new=AsyncMock(return_value=[deal])), \
             patch.object(worker.db, "claim_chain_payout", new=AsyncMock(return_value=deal)), \
             patch.object(worker.db, "record_chain_payout_step", new=AsyncMock()) as record_step, \
             patch.object(worker.ton_service, "execute_atomic_payout", new=AsyncMock(side_effect=submit_then_fail_fee)), \
             patch.object(worker.db, "complete_deal_payouts", new=AsyncMock()) as finish, \
             patch.object(worker.db, "mark_chain_payout_manual_review", new=AsyncMock()) as review, \
             patch.object(worker, "notify_deal_users", new=AsyncMock()):
            await worker.process_chain_payout_jobs()

        self.assertEqual(
            [(call.args[1], call.args[2]) for call in record_step.await_args_list],
            [("nft", "nft-submitted"), ("seller", "seller-submitted")],
        )
        finish.assert_not_awaited()
        review.assert_awaited_once_with("SD-PARTIAL1", "fee transfer outcome unknown")

    async def test_uncertain_chain_payout_is_quarantined_not_retried(self):
        deal = {"deal_code": "SD-ABC123", "payout_state": "pending"}
        with patch.object(worker.settings, "TON_NETWORK", "testnet"), \
             patch.object(worker.settings, "WALLET_CUSTODY_ENABLED", True), \
             patch.object(worker.settings, "PAYOUT_AUTOMATION_ENABLED", True), \
             patch.object(worker.db, "mark_stale_chain_payouts_for_review", new=AsyncMock()), \
             patch.object(worker.db, "list_chain_payouts_for_review", new=AsyncMock(return_value=[deal])), \
             patch.object(worker.db, "claim_chain_payout", new=AsyncMock(return_value=deal)), \
             patch.object(worker.ton_service, "execute_atomic_payout", new=AsyncMock(side_effect=TimeoutError("broadcast outcome unknown"))), \
             patch.object(worker.db, "complete_deal_payouts", new=AsyncMock()) as finish, \
             patch.object(worker.db, "mark_chain_payout_manual_review", new=AsyncMock()) as review, \
             patch.object(worker, "notify_deal_users", new=AsyncMock()):
            await worker.process_chain_payout_jobs()

        finish.assert_not_awaited()
        review.assert_awaited_once()
        self.assertIn("broadcast outcome unknown", review.await_args.args[1])

    async def test_refund_is_sent_only_from_worker_and_owner_is_checked(self):
        deal = {
            "deal_code": "SD-ABC123",
            "nft_address": "nft",
            "seller_wallet": "seller",
        }
        returned = {**deal, "status": "refunded"}
        with patch.object(worker.settings, "TON_NETWORK", "testnet"), \
             patch.object(worker.settings, "WALLET_CUSTODY_ENABLED", True), \
             patch.object(worker.settings, "PAYOUT_AUTOMATION_ENABLED", True), \
             patch.object(worker.db, "mark_stale_nft_refunds_for_review", new=AsyncMock()), \
             patch.object(worker.db, "list_pending_nft_refunds", new=AsyncMock(return_value=[deal])), \
             patch.object(worker.db, "claim_nft_refund_job", new=AsyncMock(return_value=deal)) as claim, \
             patch.object(worker.ton_service, "is_nft_owned_by_escrow", new=AsyncMock(return_value=True)), \
             patch.object(worker.ton_service, "transfer_nft", new=AsyncMock(return_value="refund-hash")) as send, \
             patch.object(worker.db, "record_nft_refund_submission", new=AsyncMock()) as record, \
             patch.object(worker.asyncio, "sleep", new=AsyncMock()), \
             patch.object(worker.ton_service, "verify_nft_transfer_received", new=AsyncMock(return_value="seller-receipt-hash")), \
             patch.object(worker.db, "mark_nft_returned", new=AsyncMock(return_value=returned)) as finish, \
             patch.object(worker.db, "mark_refund_manual_review", new=AsyncMock()) as review, \
             patch.object(worker, "notify_deal_users", new=AsyncMock()):
            with patch.object(worker, "addresses_equal", return_value=True):
                await worker.process_nft_refund_jobs()

        claim.assert_awaited_once_with("SD-ABC123")
        send.assert_awaited_once_with("nft", "seller")
        record.assert_awaited_once_with("SD-ABC123", "refund-hash")
        finish.assert_awaited_once_with("SD-ABC123", "refund-hash", "seller-receipt-hash")
        review.assert_not_awaited()

    async def test_refund_requires_both_custody_and_payout_opt_in(self):
        for custody, payout in ((False, False), (True, False), (False, True)):
            with self.subTest(custody=custody, payout=payout), \
                 patch.object(worker.settings, "WALLET_CUSTODY_ENABLED", custody), \
                 patch.object(worker.settings, "PAYOUT_AUTOMATION_ENABLED", payout), \
                 patch.object(worker.db, "mark_stale_nft_refunds_for_review", new=AsyncMock()), \
             patch.object(worker.db, "list_pending_nft_refunds", new=AsyncMock()) as jobs, \
                 patch.object(worker.ton_service, "transfer_nft", new=AsyncMock()) as send:
                await worker.process_nft_refund_jobs()
            jobs.assert_not_awaited()
            send.assert_not_awaited()

    async def test_refund_with_unverified_ownership_goes_to_manual_review(self):
        deal = {"deal_code": "SD-ABC123", "nft_address": "nft", "seller_wallet": "seller"}
        with patch.object(worker.settings, "TON_NETWORK", "testnet"), \
             patch.object(worker.settings, "WALLET_CUSTODY_ENABLED", True), \
             patch.object(worker.settings, "PAYOUT_AUTOMATION_ENABLED", True), \
             patch.object(worker.db, "mark_stale_nft_refunds_for_review", new=AsyncMock()), \
             patch.object(worker.db, "list_pending_nft_refunds", new=AsyncMock(return_value=[deal])), \
             patch.object(worker.db, "claim_nft_refund_job", new=AsyncMock(return_value=deal)), \
             patch.object(worker.ton_service, "is_nft_owned_by_escrow", new=AsyncMock(return_value=False)), \
             patch.object(worker.ton_service, "transfer_nft", new=AsyncMock()) as send, \
             patch.object(worker.db, "mark_refund_manual_review", new=AsyncMock()) as review, \
             patch.object(worker, "notify_deal_users", new=AsyncMock()):
            await worker.process_nft_refund_jobs()

        send.assert_not_awaited()
        review.assert_awaited_once()


    async def test_wallet_withdrawal_is_paid_only_after_recipient_confirmation(self):
        job = {
            "id": 42,
            "destination_wallet": "0:" + "6" * 64,
            "amount_ton": Decimal("1.25"),
        }
        with patch.object(worker.settings, "WALLET_CUSTODY_ENABLED", True), \
             patch.object(worker.settings, "PAYOUT_AUTOMATION_ENABLED", True), \
             patch.object(worker.wallet_service, "mark_stale_withdrawals_for_review", new=AsyncMock()) as stale, \
             patch.object(worker.wallet_service, "list_approved_withdrawals", new=AsyncMock(return_value=[job])), \
             patch.object(worker.wallet_service, "claim_withdrawal", new=AsyncMock(return_value=job)), \
             patch.object(worker.ton_service, "_escrow_address", "0:" + "7" * 64), \
             patch.object(worker.ton_service, "transfer_ton", new=AsyncMock(return_value="submitted-hash")) as send, \
             patch.object(worker.ton_service, "verify_ton_transfer_received", new=AsyncMock(return_value="recipient-hash")) as verify, \
             patch.object(worker.wallet_service, "record_withdrawal_submission", new=AsyncMock()) as record, \
             patch.object(worker.wallet_service, "mark_withdrawal_paid", new=AsyncMock()) as paid, \
             patch.object(worker.wallet_service, "mark_withdrawal_manual_review", new=AsyncMock()) as review:
            await worker.process_wallet_withdrawal_jobs()

        stale.assert_awaited_once()
        send.assert_awaited_once_with(
            destination_wallet=job["destination_wallet"],
            amount_ton=Decimal("1.25"),
            comment="SnapDeal withdrawal #42",
        )
        verify.assert_awaited_once_with(
            job["destination_wallet"],
            Decimal("1.25"),
            "SnapDeal withdrawal #42",
            expected_sender="0:" + "7" * 64,
        )
        record.assert_awaited_once_with(42, "submitted-hash")
        paid.assert_awaited_once_with(42, None, "recipient-hash", from_worker=True)
        review.assert_not_awaited()

    async def test_unconfirmed_wallet_withdrawal_enters_manual_review(self):
        job = {
            "id": 43,
            "destination_wallet": "0:" + "8" * 64,
            "amount_ton": Decimal("2"),
        }
        with patch.object(worker.settings, "WALLET_CUSTODY_ENABLED", True), \
             patch.object(worker.settings, "PAYOUT_AUTOMATION_ENABLED", True), \
             patch.object(worker.wallet_service, "mark_stale_withdrawals_for_review", new=AsyncMock()), \
             patch.object(worker.wallet_service, "list_approved_withdrawals", new=AsyncMock(return_value=[job])), \
             patch.object(worker.wallet_service, "claim_withdrawal", new=AsyncMock(return_value=job)), \
             patch.object(worker.ton_service, "transfer_ton", new=AsyncMock(return_value="submitted-hash")), \
             patch.object(worker.ton_service, "verify_ton_transfer_received", new=AsyncMock(side_effect=RuntimeError("recipient trace pending"))), \
             patch.object(worker.wallet_service, "record_withdrawal_submission", new=AsyncMock()) as record, \
             patch.object(worker.wallet_service, "mark_withdrawal_paid", new=AsyncMock()) as paid, \
             patch.object(worker.wallet_service, "mark_withdrawal_manual_review", new=AsyncMock()) as review:
            await worker.process_wallet_withdrawal_jobs()

        record.assert_awaited_once_with(43, "submitted-hash")
        paid.assert_not_awaited()
        review.assert_awaited_once()
        self.assertEqual(review.await_args.args[0], 43)
        self.assertIn("recipient trace pending", review.await_args.args[1])
        self.assertIn("submitted transaction hash: submitted-hash", review.await_args.args[1])


    async def test_chain_payout_requires_explicit_opt_in_on_testnet(self):
        with patch.object(worker.settings, "TON_NETWORK", "testnet"), patch.object(worker.settings, "WALLET_CUSTODY_ENABLED", False), patch.object(worker.settings, "PAYOUT_AUTOMATION_ENABLED", False):
            self.assertFalse(worker.chain_payout_automation_enabled())

        with patch.object(worker.settings, "TON_NETWORK", "testnet"), patch.object(worker.settings, "WALLET_CUSTODY_ENABLED", True), patch.object(worker.settings, "PAYOUT_AUTOMATION_ENABLED", False):
            self.assertFalse(worker.chain_payout_automation_enabled())

        with patch.object(worker.settings, "TON_NETWORK", "testnet"), patch.object(worker.settings, "WALLET_CUSTODY_ENABLED", True), patch.object(worker.settings, "PAYOUT_AUTOMATION_ENABLED", True):
            self.assertTrue(worker.chain_payout_automation_enabled())


    async def test_restarted_worker_never_rebroadcasts_a_partially_submitted_payout(self):
        # A persisted in-flight step means a prior worker may already have
        # broadcast a transaction. Recovery must quarantine/reconcile, not resend.
        for state in ("sending", "nft_sent", "seller_paid", "fee_paid", "manual_review"):
            with self.subTest(payout_state=state), \
                 patch.object(worker.settings, "TON_NETWORK", "testnet"), \
                 patch.object(worker.settings, "WALLET_CUSTODY_ENABLED", True), \
                 patch.object(worker.settings, "PAYOUT_AUTOMATION_ENABLED", True), \
                 patch.object(worker.db, "mark_stale_chain_payouts_for_review", new=AsyncMock()) as stale, \
                 patch.object(worker.db, "list_chain_payouts_for_review", new=AsyncMock(
                     return_value=[{"deal_code": "SD-RESTART1", "payout_state": state}]
                 )), \
                 patch.object(worker.db, "claim_chain_payout", new=AsyncMock()) as claim, \
                 patch.object(worker.ton_service, "execute_atomic_payout", new=AsyncMock()) as send:
                await worker.process_chain_payout_jobs()

            stale.assert_awaited_once_with(stale_minutes=5)
            claim.assert_not_awaited()
            send.assert_not_awaited()

    async def test_concurrent_or_repeated_worker_scan_does_not_send_when_claim_is_lost(self):
        deal = {
            "deal_code": "SD-DUPLICATE1",
            "payout_state": "pending",
            "buyer_wallet": "buyer",
            "seller_wallet": "seller",
            "nft_address": "nft",
            "price_ton": "10",
            "fee_ton": "0.5",
        }
        with patch.object(worker.settings, "TON_NETWORK", "testnet"), \
             patch.object(worker.settings, "WALLET_CUSTODY_ENABLED", True), \
             patch.object(worker.settings, "PAYOUT_AUTOMATION_ENABLED", True), \
             patch.object(worker.db, "mark_stale_chain_payouts_for_review", new=AsyncMock()), \
             patch.object(worker.db, "list_chain_payouts_for_review", new=AsyncMock(return_value=[deal])), \
             patch.object(worker.db, "claim_chain_payout", new=AsyncMock(return_value=None)) as claim, \
             patch.object(worker.ton_service, "execute_atomic_payout", new=AsyncMock()) as send, \
             patch.object(worker, "notify_deal_users", new=AsyncMock()):
            await worker.process_chain_payout_jobs()
            await worker.process_chain_payout_jobs()

        self.assertEqual(claim.await_count, 2)
        send.assert_not_awaited()


    async def test_stale_refunds_are_quarantined_even_when_automation_is_disabled(self):
        with patch.object(worker.settings, "WALLET_CUSTODY_ENABLED", False), \
             patch.object(worker.settings, "PAYOUT_AUTOMATION_ENABLED", False), \
             patch.object(worker.db, "mark_stale_nft_refunds_for_review", new=AsyncMock()) as stale, \
             patch.object(worker.db, "list_pending_nft_refunds", new=AsyncMock()) as jobs, \
             patch.object(worker.ton_service, "transfer_nft", new=AsyncMock()) as send:
            await worker.process_nft_refund_jobs()

        stale.assert_awaited_once_with(stale_minutes=5)
        jobs.assert_not_awaited()
        send.assert_not_awaited()

    async def test_stale_internal_wallet_payouts_are_quarantined_even_when_automation_is_disabled(self):
        with patch.object(worker.settings, "WALLET_CUSTODY_ENABLED", False), \
             patch.object(worker.settings, "PAYOUT_AUTOMATION_ENABLED", False), \
             patch.object(worker.db, "mark_stale_wallet_payouts_for_review", new=AsyncMock()) as stale, \
             patch.object(worker.db, "list_wallet_payout_jobs", new=AsyncMock()) as jobs, \
             patch.object(worker.ton_service, "transfer_nft", new=AsyncMock()) as send:
            await worker.process_wallet_payout_jobs()

        stale.assert_awaited_once_with(stale_minutes=5)
        jobs.assert_not_awaited()
        send.assert_not_awaited()


if __name__ == "__main__":
    unittest.main()
