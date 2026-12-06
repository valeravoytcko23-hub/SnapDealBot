import unittest
from datetime import datetime, timezone
from decimal import Decimal

from unittest.mock import AsyncMock, patch

from app.main import api_get_deal, serialize_public_deal


class PublicDealSerializationTests(unittest.IsolatedAsyncioTestCase):
    def test_public_preview_excludes_participant_and_financial_internals(self):
        deal = {
            "deal_code": "SD-ABC123",
            "creator_role": "seller",
            "status": "created",
            "nft_address": "EQExampleNftAddress",
            "nft_name": "Example NFT",
            "price_ton": Decimal("12.500000"),
            "fee_ton": Decimal("0.375000"),
            "total_buyer_ton": Decimal("13.025000"),
            "terms_note": "Public deal terms",
            "created_at": datetime(2026, 12, 6, tzinfo=timezone.utc),
            "creator_id": 1001,
            "seller_id": 1001,
            "buyer_id": None,
            "seller_wallet": "EQ_PRIVATE_SELLER_WALLET",
            "buyer_wallet": None,
            "payout_error": "internal provider detail",
            "chain_tx_hash": "private-chain-reference",
            "admin_note": "internal note",
        }

        public = serialize_public_deal(deal)

        self.assertEqual(public["deal_code"], "SD-ABC123")
        self.assertEqual(public["price_ton"], "12.500000")
        self.assertEqual(public["created_at"], "2026-12-06T00:00:00+00:00")
        for private_key in (
            "creator_id", "seller_id", "buyer_id", "seller_wallet",
            "buyer_wallet", "payout_error", "chain_tx_hash", "admin_note",
        ):
            self.assertNotIn(private_key, public)

    def test_public_preview_does_not_mutate_source(self):
        deal = {"deal_code": "SD-ABC123", "seller_wallet": "private"}
        serialize_public_deal(deal)
        self.assertEqual(deal["seller_wallet"], "private")

    async def test_non_participant_route_returns_redacted_deal(self):
        deal = {
            "deal_code": "SD-ABC123", "creator_id": 1001, "seller_id": 1001,
            "buyer_id": None, "seller_wallet": "private-wallet",
            "status": "created", "price_ton": Decimal("12.5"),
        }
        with patch("app.main.db.get_deal", new=AsyncMock(return_value=deal)):
            response = await api_get_deal("SD-ABC123", {"id": 9999})

        self.assertNotIn("seller_id", response["deal"])
        self.assertNotIn("seller_wallet", response["deal"])
        self.assertEqual(response["deal"]["deal_code"], "SD-ABC123")
        self.assertEqual(response["messages"], [])

    async def test_participant_route_retains_private_room_fields_and_messages(self):
        deal = {
            "deal_code": "SD-ABC123", "creator_id": 1001, "seller_id": 1001,
            "buyer_id": None, "seller_wallet": "participant-wallet",
            "status": "created",
        }
        messages = [{"id": 1, "sender_role": "seller", "message": "hello",
                     "created_at": datetime(2026, 12, 6, tzinfo=timezone.utc)}]
        with patch("app.main.db.get_deal", new=AsyncMock(return_value=deal)), patch(
            "app.main.db.get_deal_messages", new=AsyncMock(return_value=messages)
        ), patch("app.main.db.get_deal_review_context", new=AsyncMock(return_value=None)):
            response = await api_get_deal("SD-ABC123", {"id": 1001})

        self.assertEqual(response["deal"]["seller_wallet"], "participant-wallet")
        self.assertEqual(len(response["messages"]), 1)


if __name__ == "__main__":
    unittest.main()
