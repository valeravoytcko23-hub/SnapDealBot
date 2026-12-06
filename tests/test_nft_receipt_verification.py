import unittest
from unittest.mock import AsyncMock, patch

from app.ton_service import TonService, normalize_ton_address


class NftReceiptVerificationTests(unittest.IsolatedAsyncioTestCase):
    async def test_requires_matching_finalized_ownership_notification_and_current_owner(self):
        service = TonService()
        nft = "0:" + "1" * 64
        recipient = "0:" + "2" * 64
        previous_owner = "0:" + "3" * 64
        tx_hash = "CaseSensitiveReceiptHash"
        transaction = {"hash": tx_hash, "lt": 123}
        candidate = {"kind": "nft_ownership_assigned", "transaction_hash": tx_hash, "nft_item_address": nft, "previous_owner": previous_owner, "recipient": recipient}
        with patch.object(service, "fetch_account_transactions", new=AsyncMock(return_value=[transaction])) as fetch, patch.object(service, "fetch_trace", new=AsyncMock(return_value={"transaction": {}})) as trace, patch.object(service, "get_nft_info", new=AsyncMock(return_value={"owner_address": recipient})) as owner, patch("app.ton_service.extract_nft_ownership_notification_candidate", return_value=candidate), patch("app.ton_service.validate_finalized_trace", return_value=(True, "finalized")), patch("app.ton_service.addresses_equal", return_value=True):
            result = await service.verify_nft_transfer_received(nft, recipient, expected_previous_owner=previous_owner, attempts=1)
        self.assertEqual(result, tx_hash)
        fetch.assert_awaited_once_with(normalize_ton_address(recipient), limit=100)
        trace.assert_awaited_once_with(tx_hash)
        owner.assert_awaited_once_with(normalize_ton_address(nft))

    async def test_rejects_non_finalized_ownership_notification(self):
        service = TonService()
        nft = "0:" + "1" * 64
        recipient = "0:" + "2" * 64
        previous_owner = "0:" + "3" * 64
        transaction = {"hash": "unfinalized", "lt": 123}
        candidate = {"kind": "nft_ownership_assigned", "transaction_hash": "unfinalized", "nft_item_address": nft, "previous_owner": previous_owner, "recipient": recipient}
        with patch.object(service, "fetch_account_transactions", new=AsyncMock(return_value=[transaction])), patch.object(service, "fetch_trace", new=AsyncMock(return_value={"transaction": {}})), patch.object(service, "get_nft_info", new=AsyncMock(return_value={"owner_address": recipient})), patch("app.ton_service.extract_nft_ownership_notification_candidate", return_value=candidate), patch("app.ton_service.validate_finalized_trace", return_value=(False, "pending")), patch("app.ton_service.addresses_equal", return_value=True), patch("app.ton_service.asyncio.sleep", new=AsyncMock()):
            with self.assertRaisesRegex(RuntimeError, "lacks a finalized ownership notification"):
                await service.verify_nft_transfer_received(nft, recipient, expected_previous_owner=previous_owner, attempts=1)


if __name__ == "__main__":
    unittest.main()
