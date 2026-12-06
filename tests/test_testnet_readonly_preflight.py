import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from scripts.testnet_readonly_preflight import (
    run_preflight,
    validate_read_only_config,
)


def config(**overrides):
    values = {
        "TON_NETWORK": "testnet",
        "tonapi_base_url": "https://testnet.tonapi.io",
        "TONAPI_KEY": "testnet-read-only-key",
        "DATABASE_URL": "postgresql://test",
        "ESCROW_MNEMONIC": "",
        "WALLET_CUSTODY_ENABLED": False,
        "PAYOUT_AUTOMATION_ENABLED": False,
        "TON_HIGH_LEVEL_EVENTS_ENABLED": False,
        "ESCROW_ADDRESS": "0:" + "1" * 64,
        "FEE_WALLET": "0:" + "2" * 64,
    }
    values.update(overrides)
    return SimpleNamespace(**values)


class TestnetReadOnlyPreflightTests(unittest.IsolatedAsyncioTestCase):
    def test_valid_config_returns_only_public_normalized_wallets(self):
        addresses = validate_read_only_config(config())
        self.assertEqual(set(addresses), {"ESCROW_ADDRESS", "FEE_WALLET"})
        self.assertNotIn("MNEMONIC", str(addresses))

    def test_rejects_mainnet_and_signing_secret(self):
        with self.assertRaisesRegex(ValueError, "TON_NETWORK must be testnet"):
            validate_read_only_config(config(TON_NETWORK="mainnet", tonapi_base_url="https://tonapi.io"))
        with self.assertRaisesRegex(ValueError, "ESCROW_MNEMONIC must not be present"):
            validate_read_only_config(config(ESCROW_MNEMONIC="never-print-this-secret"))

    def test_rejects_enabled_custody_and_high_level_event_decoder(self):
        with self.assertRaisesRegex(ValueError, "custody and payout automation"):
            validate_read_only_config(config(WALLET_CUSTODY_ENABLED=True))
        with self.assertRaisesRegex(ValueError, "TON_HIGH_LEVEL_EVENTS_ENABLED"):
            validate_read_only_config(config(TON_HIGH_LEVEL_EVENTS_ENABLED=True))

    def test_rejects_same_escrow_and_fee_wallet(self):
        same = "0:" + "1" * 64
        with self.assertRaisesRegex(ValueError, "must be different wallets"):
            validate_read_only_config(config(FEE_WALLET=same))

    async def test_runs_only_read_checks_and_can_validate_nft_owner(self):
        cfg = config()
        with patch(
            "scripts.testnet_readonly_preflight._check_account", new=AsyncMock()
        ) as account, patch(
            "scripts.testnet_readonly_preflight._check_nft_owner", new=AsyncMock()
        ) as nft, patch(
            "scripts.testnet_readonly_preflight._check_database", new=AsyncMock()
        ) as database, patch(
            "scripts.testnet_readonly_preflight.httpx.AsyncClient"
        ) as client:
            client.return_value.__aenter__ = AsyncMock(return_value=object())
            client.return_value.__aexit__ = AsyncMock(return_value=False)
            checks = await run_preflight(
                cfg,
                seller_wallet="0:" + "3" * 64,
                buyer_wallet="0:" + "4" * 64,
                nft_address="0:" + "5" * 64,
            )
        self.assertEqual(account.await_count, 4)
        nft.assert_awaited_once()
        database.assert_awaited_once_with(cfg.DATABASE_URL)
        self.assertTrue(any("NFT is currently owned by seller" in item for item in checks))

    async def test_rejects_duplicate_buyer_and_seller_wallets(self):
        same = "0:" + "3" * 64
        with self.assertRaisesRegex(ValueError, "seller and buyer must be different"):
            await run_preflight(
                config(), seller_wallet=same, buyer_wallet=same
            )


if __name__ == "__main__":
    unittest.main()
