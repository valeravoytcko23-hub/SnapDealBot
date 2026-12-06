import unittest
from decimal import Decimal
from unittest.mock import AsyncMock, patch

from fastapi import HTTPException

from app import main


class AdminChainReconciliationTests(unittest.IsolatedAsyncioTestCase):
    async def test_chain_reconciliation_verifies_all_legs_before_atomic_settlement(self):
        deal = {
            "deal_code": "SD-ABC123",
            "status": "paid",
            "payment_source": "chain",
            "payout_state": "manual_review",
            "nft_address": "0:" + "1" * 64,
            "buyer_wallet": "0:" + "2" * 64,
            "seller_wallet": "0:" + "3" * 64,
            "price_ton": Decimal("9.5"),
            "fee_ton": Decimal("0.5"),
        }
        completed = {**deal, "status": "completed", "payout_state": "completed"}
        with patch.object(main, "require_admin", return_value=77), \
             patch.object(main.db, "get_deal", new=AsyncMock(return_value=deal)), \
             patch.object(main.ton_service, "verify_nft_transfer_received", new=AsyncMock(return_value="nft-rec")) as verify_nft, \
             patch.object(main.ton_service, "verify_ton_transfer_received", new=AsyncMock(side_effect=["seller-rec", "fee-rec"])) as verify_ton, \
             patch.object(main.db, "admin_complete_chain_payout_reconciliation", new=AsyncMock(return_value=completed)) as finalize, \
             patch.object(main, "write_admin_audit", new=AsyncMock()) as audit, \
             patch.object(main, "notify_deal_users", new=AsyncMock()), \
             patch.object(main.settings, "FEE_WALLET", "0:" + "4" * 64):
            result = await main.api_admin_reconcile_chain_payout("SD-ABC123", tg_user={"id": 77})

        verify_nft.assert_awaited_once()
        self.assertEqual(verify_nft.await_args.kwargs["expected_previous_owner"], main.ton_service.escrow_address)
        self.assertEqual(verify_ton.await_count, 2)
        self.assertEqual(verify_ton.await_args_list[0].args[1], Decimal("9.5"))
        self.assertEqual(verify_ton.await_args_list[1].args[1], Decimal("0.5"))
        finalize.assert_awaited_once_with("SD-ABC123", "nft-rec", "seller-rec", "fee-rec", 77)
        audit.assert_awaited_once()
        self.assertEqual(result["status"], "reconciled")

    async def test_chain_reconciliation_does_not_finalize_if_any_receipt_is_missing(self):
        deal = {
            "deal_code": "SD-ABC123", "status": "paid", "payment_source": "chain",
            "payout_state": "manual_review", "nft_address": "0:" + "1" * 64,
            "buyer_wallet": "0:" + "2" * 64, "seller_wallet": "0:" + "3" * 64,
            "price_ton": Decimal("9.5"), "fee_ton": Decimal("0"),
        }
        with patch.object(main, "require_admin", return_value=77), \
             patch.object(main.db, "get_deal", new=AsyncMock(return_value=deal)), \
             patch.object(main.ton_service, "verify_nft_transfer_received", new=AsyncMock(side_effect=RuntimeError("receipt missing"))), \
             patch.object(main.db, "admin_complete_chain_payout_reconciliation", new=AsyncMock()) as finalize:
            with self.assertRaises(HTTPException) as raised:
                await main.api_admin_reconcile_chain_payout("SD-ABC123", tg_user={"id": 77})
        self.assertEqual(raised.exception.status_code, 409)
        finalize.assert_not_awaited()

    async def test_refund_reconciliation_uses_chain_verified_receipt(self):
        deal = {
            "deal_code": "SD-REFUND1", "status": "refund_review",
            "nft_address": "0:" + "1" * 64, "seller_wallet": "0:" + "3" * 64,
        }
        updated = {**deal, "status": "refunded"}
        with patch.object(main, "require_admin", return_value=77), \
             patch.object(main.db, "get_deal", new=AsyncMock(return_value=deal)), \
             patch.object(main.ton_service, "verify_nft_transfer_received", new=AsyncMock(return_value="seller-nft-rec")) as verify, \
             patch.object(main.db, "admin_reconcile_nft_refund", new=AsyncMock(return_value=updated)) as finalize, \
             patch.object(main, "write_admin_audit", new=AsyncMock()), \
             patch.object(main, "notify_deal_users", new=AsyncMock()):
            result = await main.api_admin_reconcile_nft_refund("SD-REFUND1", tg_user={"id": 77})
        verify.assert_awaited_once()
        finalize.assert_awaited_once_with("SD-REFUND1", "seller-nft-rec", 77)
        self.assertEqual(result["status"], "reconciled")


if __name__ == "__main__":
    unittest.main()
