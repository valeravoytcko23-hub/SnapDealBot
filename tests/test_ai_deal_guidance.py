import unittest
from unittest.mock import AsyncMock, patch

from app.ai_service import AIService
from app.config import settings


class AIDealGuidanceTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.old_commission = settings.COMMISSION_PERCENT
        self.old_gas = settings.GAS_RESERVE_TON
        self.old_timeout = settings.STEP_TIMEOUT_MINUTES
        self.old_custody = settings.WALLET_CUSTODY_ENABLED
        self.old_payouts = settings.PAYOUT_AUTOMATION_ENABLED

    async def asyncTearDown(self):
        settings.COMMISSION_PERCENT = self.old_commission
        settings.GAS_RESERVE_TON = self.old_gas
        settings.STEP_TIMEOUT_MINUTES = self.old_timeout
        settings.WALLET_CUSTODY_ENABLED = self.old_custody
        settings.PAYOUT_AUTOMATION_ENABLED = self.old_payouts

    async def test_prompt_uses_current_fees_and_does_not_claim_disabled_payouts(self):
        settings.COMMISSION_PERCENT = 3
        settings.GAS_RESERVE_TON = 0.15
        settings.STEP_TIMEOUT_MINUTES = 20
        settings.WALLET_CUSTODY_ENABLED = False
        settings.PAYOUT_AUTOMATION_ENABLED = False
        service = AIService()
        service._chat_text = AsyncMock(return_value="Ответ")
        deal = {
            "deal_code": "SD-ABC123", "status": "paid", "nft_name": "NFT",
            "nft_verified": True, "price_ton": "10", "fee_ton": "0.3",
            "total_buyer_ton": "10.45",
        }

        result = await service.deal_assistant_reply(deal, [], "Каков статус?")

        prompt = service._chat_text.await_args.args[0]
        self.assertEqual(result, "Ответ")
        self.assertIn("3%", prompt)
        self.assertIn("0.15 TON", prompt)
        self.assertIn("20 минут", prompt)
        self.assertIn("Автоматические выплаты отключены", prompt)
        self.assertNotIn("комиссия 5%", prompt)
        self.assertNotIn("минимум 0.2 TON", prompt)
        self.assertNotIn("система автоматически отправляет NFT", prompt)

    async def test_prompt_only_mentions_worker_payouts_when_both_gates_are_enabled(self):
        settings.WALLET_CUSTODY_ENABLED = True
        settings.PAYOUT_AUTOMATION_ENABLED = True
        service = AIService()
        service._chat_text = AsyncMock(return_value="Ответ")
        deal = {
            "deal_code": "SD-ABC123", "status": "paid", "nft_name": "NFT",
            "nft_verified": True, "price_ton": "10", "fee_ton": "0.3",
            "total_buyer_ton": "10.45",
        }

        await service.deal_assistant_reply(deal, [], "Каков статус?")

        prompt = service._chat_text.await_args.args[0]
        self.assertIn("специально настроенном worker", prompt)
        self.assertIn("никогда не утверждай, что выплата завершена", prompt)


if __name__ == "__main__":
    unittest.main()
