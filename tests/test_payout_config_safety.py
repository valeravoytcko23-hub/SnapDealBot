import unittest

from pydantic import ValidationError

from app.config import Settings


BASE = {
    "TON_NETWORK": "testnet",
    "WALLET_CUSTODY_ENABLED": True,
    "PAYOUT_AUTOMATION_ENABLED": True,
    "TESTNET_PAYOUT_REHEARSAL_ENABLED": True,
    "API_BACKGROUND_TASKS_ENABLED": False,
    "WORKER_BLOCKCHAIN_WATCHER_ENABLED": True,
    "WORKER_TELEGRAM_POLLING_ENABLED": True,
    "DATABASE_URL": "postgresql://testnet-db",
    "TONAPI_KEY": "testnet-key",
    "ESCROW_ADDRESS": "testnet-escrow",
    "ESCROW_MNEMONIC": "testnet-only-mnemonic",
    "FEE_WALLET": "testnet-fee-wallet",
}


class PayoutConfigSafetyTests(unittest.TestCase):
    def test_read_only_free_defaults_are_valid(self):
        config = Settings(_env_file=None)
        self.assertEqual(config.TON_NETWORK, "testnet")
        self.assertFalse(config.WALLET_CUSTODY_ENABLED)
        self.assertFalse(config.PAYOUT_AUTOMATION_ENABLED)
        self.assertFalse(config.TESTNET_PAYOUT_REHEARSAL_ENABLED)

    def test_isolated_testnet_payout_worker_configuration_is_valid(self):
        config = Settings(_env_file=None, **BASE)
        self.assertTrue(config.PAYOUT_AUTOMATION_ENABLED)

    def test_mainnet_payout_configuration_is_rejected(self):
        with self.assertRaisesRegex(ValidationError, "restricted to TON Testnet"):
            Settings(_env_file=None, **{**BASE, "TON_NETWORK": "mainnet"})

    def test_payouts_require_separate_testnet_opt_in(self):
        with self.assertRaisesRegex(ValidationError, "TESTNET_PAYOUT_REHEARSAL_ENABLED"):
            Settings(_env_file=None, **{**BASE, "TESTNET_PAYOUT_REHEARSAL_ENABLED": False})

    def test_payouts_require_api_consumer_cutover(self):
        with self.assertRaisesRegex(ValidationError, "API_BACKGROUND_TASKS_ENABLED=false"):
            Settings(_env_file=None, **{**BASE, "API_BACKGROUND_TASKS_ENABLED": True})

    def test_payouts_require_both_dedicated_worker_consumers(self):
        with self.assertRaisesRegex(ValidationError, "both dedicated worker consumers"):
            Settings(_env_file=None, **{**BASE, "WORKER_TELEGRAM_POLLING_ENABLED": False})

    def test_payouts_require_isolated_database_and_signing_credentials(self):
        with self.assertRaisesRegex(ValidationError, "missing required settings"):
            Settings(_env_file=None, **{**BASE, "ESCROW_MNEMONIC": ""})


if __name__ == "__main__":
    unittest.main()
