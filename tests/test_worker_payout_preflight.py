import unittest
from types import SimpleNamespace

from app.worker_main import validate_worker_runtime


def config(**overrides):
    values = {
        "WALLET_CUSTODY_ENABLED": False,
        "PAYOUT_AUTOMATION_ENABLED": False,
        "TESTNET_PAYOUT_REHEARSAL_ENABLED": False,
        "TON_NETWORK": "testnet",
        "WORKER_BLOCKCHAIN_WATCHER_ENABLED": False,
        "WORKER_TELEGRAM_POLLING_ENABLED": False,
        "API_BACKGROUND_TASKS_ENABLED": True,
        "DATABASE_URL": "",
        "TONAPI_KEY": "",
        "ESCROW_ADDRESS": "",
        "ESCROW_MNEMONIC": "",
        "FEE_WALLET": "",
    }
    values.update(overrides)
    return SimpleNamespace(**values)


class WorkerPayoutPreflightTests(unittest.TestCase):
    def test_read_only_free_runtime_is_allowed(self):
        validate_worker_runtime(config())

    def test_custody_and_payout_flags_must_match(self):
        with self.assertRaisesRegex(RuntimeError, "must be enabled together"):
            validate_worker_runtime(config(WALLET_CUSTODY_ENABLED=True))

    def test_worker_consumers_require_api_cutover(self):
        with self.assertRaisesRegex(RuntimeError, "Disable API_BACKGROUND_TASKS_ENABLED"):
            validate_worker_runtime(config(WORKER_BLOCKCHAIN_WATCHER_ENABLED=True))

    def test_mainnet_signing_is_blocked(self):
        with self.assertRaisesRegex(RuntimeError, "restricted to TON Testnet"):
            validate_worker_runtime(config(
                WALLET_CUSTODY_ENABLED=True,
                PAYOUT_AUTOMATION_ENABLED=True,
                TESTNET_PAYOUT_REHEARSAL_ENABLED=True,
                TON_NETWORK="mainnet",
            ))

    def test_signing_requires_separate_testnet_opt_in(self):
        with self.assertRaisesRegex(RuntimeError, "TESTNET_PAYOUT_REHEARSAL_ENABLED"):
            validate_worker_runtime(config(
                WALLET_CUSTODY_ENABLED=True,
                PAYOUT_AUTOMATION_ENABLED=True,
            ))

    def test_signing_requires_worker_consumers(self):
        with self.assertRaisesRegex(RuntimeError, "WORKER_BLOCKCHAIN_WATCHER_ENABLED"):
            validate_worker_runtime(config(
                WALLET_CUSTODY_ENABLED=True,
                PAYOUT_AUTOMATION_ENABLED=True,
                TESTNET_PAYOUT_REHEARSAL_ENABLED=True,
                API_BACKGROUND_TASKS_ENABLED=False,
            ))

    def test_signing_requires_all_testnet_credentials(self):
        with self.assertRaisesRegex(RuntimeError, "missing required settings"):
            validate_worker_runtime(config(
                WALLET_CUSTODY_ENABLED=True,
                PAYOUT_AUTOMATION_ENABLED=True,
                TESTNET_PAYOUT_REHEARSAL_ENABLED=True,
                API_BACKGROUND_TASKS_ENABLED=False,
                WORKER_BLOCKCHAIN_WATCHER_ENABLED=True,
                WORKER_TELEGRAM_POLLING_ENABLED=True,
            ))

    def test_fully_isolated_testnet_rehearsal_preflight_passes(self):
        validate_worker_runtime(config(
            WALLET_CUSTODY_ENABLED=True,
            PAYOUT_AUTOMATION_ENABLED=True,
            TESTNET_PAYOUT_REHEARSAL_ENABLED=True,
            API_BACKGROUND_TASKS_ENABLED=False,
            WORKER_BLOCKCHAIN_WATCHER_ENABLED=True,
            WORKER_TELEGRAM_POLLING_ENABLED=True,
            DATABASE_URL="postgresql://testnet-db",
            TONAPI_KEY="testnet-key",
            ESCROW_ADDRESS="testnet-escrow",
            ESCROW_MNEMONIC="testnet-only-mnemonic",
            FEE_WALLET="testnet-fee-wallet",
        ))


if __name__ == "__main__":
    unittest.main()
