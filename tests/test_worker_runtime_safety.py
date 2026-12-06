import unittest
from pathlib import Path
from unittest.mock import patch

from app import worker_main
from app.config import Settings


class WorkerRuntimeSafetyTests(unittest.TestCase):
    def test_worker_starts_read_only_without_loading_mnemonic_by_default(self):
        with patch.object(worker_main.settings, "WALLET_CUSTODY_ENABLED", False), \
             patch.object(worker_main.settings, "PAYOUT_AUTOMATION_ENABLED", False), \
             patch.object(worker_main.ton_service, "init_client") as init_client, \
             patch.object(worker_main.ton_service, "init_wallet") as init_wallet:
            worker_main.initialize_ton_runtime()

        init_client.assert_called_once_with()
        init_wallet.assert_not_called()

    def test_partial_opt_in_still_does_not_load_signer(self):
        for custody, payouts in ((True, False), (False, True)):
            with self.subTest(custody=custody, payouts=payouts), \
                 patch.object(worker_main.settings, "WALLET_CUSTODY_ENABLED", custody), \
                 patch.object(worker_main.settings, "PAYOUT_AUTOMATION_ENABLED", payouts), \
                 patch.object(worker_main.ton_service, "init_client") as init_client, \
                 patch.object(worker_main.ton_service, "init_wallet") as init_wallet:
                worker_main.initialize_ton_runtime()

            init_client.assert_called_once_with()
            init_wallet.assert_not_called()

    def test_signer_is_loaded_only_after_both_explicit_opt_ins(self):
        with patch.object(worker_main.settings, "WALLET_CUSTODY_ENABLED", True), \
             patch.object(worker_main.settings, "PAYOUT_AUTOMATION_ENABLED", True), \
             patch.object(worker_main.settings, "TESTNET_PAYOUT_REHEARSAL_ENABLED", True), \
             patch.object(worker_main.settings, "TON_NETWORK", "testnet"), \
             patch.object(worker_main.settings, "WORKER_BLOCKCHAIN_WATCHER_ENABLED", True), \
             patch.object(worker_main.settings, "WORKER_TELEGRAM_POLLING_ENABLED", True), \
             patch.object(worker_main.settings, "API_BACKGROUND_TASKS_ENABLED", False), \
             patch.object(worker_main.settings, "DATABASE_URL", "postgresql://testnet-db"), \
             patch.object(worker_main.settings, "TONAPI_KEY", "testnet-key"), \
             patch.object(worker_main.settings, "ESCROW_ADDRESS", "testnet-escrow"), \
             patch.object(worker_main.settings, "ESCROW_MNEMONIC", "testnet-only-mnemonic"), \
             patch.object(worker_main.settings, "FEE_WALLET", "testnet-fee-wallet"), \
             patch.object(worker_main.ton_service, "init_client") as init_client, \
             patch.object(worker_main.ton_service, "init_wallet") as init_wallet:
            worker_main.initialize_ton_runtime()

        init_wallet.assert_called_once_with()
        init_client.assert_not_called()

    def test_background_consumer_switches_are_safe_until_staged_cutover(self):
        settings = Settings(_env_file=None)
        self.assertTrue(settings.API_BACKGROUND_TASKS_ENABLED)
        self.assertFalse(settings.WORKER_BLOCKCHAIN_WATCHER_ENABLED)
        self.assertFalse(settings.WORKER_TELEGRAM_POLLING_ENABLED)

    def test_worker_polling_requires_explicit_flag(self):
        source = Path(worker_main.__file__).read_text(encoding="utf-8")
        self.assertIn("if bot and settings.WORKER_TELEGRAM_POLLING_ENABLED:", source)


if __name__ == "__main__":
    unittest.main()
