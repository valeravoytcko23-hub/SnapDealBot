import unittest
from decimal import Decimal

from pydantic import ValidationError

from app.config import Settings


class FinancialConfigurationTests(unittest.TestCase):
    def test_only_supported_ton_networks_are_allowed(self):
        for network in ("", "devnet", "production"):
            with self.subTest(network=network):
                with self.assertRaises(ValidationError):
                    Settings(_env_file=None, TON_NETWORK=network)

    def test_legacy_high_level_event_decoder_is_forbidden_on_mainnet(self):
        with self.assertRaises(ValidationError):
            Settings(_env_file=None, TON_NETWORK="mainnet", TON_HIGH_LEVEL_EVENTS_ENABLED=True)

    def test_payout_automation_requires_custody_and_fee_wallet(self):
        with self.assertRaises(ValidationError):
            Settings(_env_file=None, PAYOUT_AUTOMATION_ENABLED=True)
        with self.assertRaises(ValidationError):
            Settings(
                _env_file=None,
                PAYOUT_AUTOMATION_ENABLED=True,
                WALLET_CUSTODY_ENABLED=True,
                ESCROW_ADDRESS="EQ-test",
            )
        with self.assertRaises(ValidationError):
            Settings(
                _env_file=None,
                PAYOUT_AUTOMATION_ENABLED=True,
                WALLET_CUSTODY_ENABLED=True,
                ESCROW_ADDRESS="EQ-test",
                FEE_WALLET="EQ-fee",
            )
        Settings(
            _env_file=None,
            TON_NETWORK="testnet",
            PAYOUT_AUTOMATION_ENABLED=True,
            WALLET_CUSTODY_ENABLED=True,
            TESTNET_PAYOUT_REHEARSAL_ENABLED=True,
            API_BACKGROUND_TASKS_ENABLED=False,
            WORKER_BLOCKCHAIN_WATCHER_ENABLED=True,
            WORKER_TELEGRAM_POLLING_ENABLED=True,
            DATABASE_URL="postgresql://testnet-db",
            TONAPI_KEY="testnet-key",
            ESCROW_ADDRESS="EQ-test",
            ESCROW_MNEMONIC="testnet-only-mnemonic",
            FEE_WALLET="EQ-fee",
        )

    def test_custody_requires_public_escrow_address(self):
        with self.assertRaises(ValidationError):
            Settings(_env_file=None, WALLET_CUSTODY_ENABLED=True)

    def test_role_map_and_nft_policy_defaults_are_safe(self):
        settings = Settings(_env_file=None)
        self.assertEqual(settings.ADMIN_ROLE_MAP, "{}")
        self.assertEqual(settings.NFT_ALLOWED_COLLECTIONS, "")
        self.assertFalse(settings.NFT_REQUIRE_VERIFIED)

    def test_default_financial_configuration_is_valid(self):
        settings = Settings(_env_file=None)
        self.assertEqual(settings.HIGH_VALUE_WITHDRAWAL_THRESHOLD_TON, Decimal("10"))
        self.assertEqual(settings.COMMISSION_PERCENT, Decimal("3.0"))

    def test_high_value_withdrawal_threshold_must_be_positive(self):
        for value in (Decimal("0"), Decimal("-1")):
            with self.subTest(value=value):
                with self.assertRaises(ValidationError):
                    Settings(_env_file=None, HIGH_VALUE_WITHDRAWAL_THRESHOLD_TON=value)

    def test_financial_defaults_are_valid_legacy_checks(self):
        settings = Settings(_env_file=None)
        self.assertEqual(settings.WALLET_DEPOSIT_FEE_PERCENT, Decimal("0.5"))
        self.assertEqual(settings.WALLET_REFERRAL_REWARD_PERCENT, Decimal("10"))

    def test_wallet_percentages_reject_negative_and_over_100_values(self):
        for field in (
            "WALLET_DEPOSIT_FEE_PERCENT",
            "VIP_SILVER_DISCOUNT_PERCENT",
            "VIP_GOLD_DISCOUNT_PERCENT",
            "VIP_PLATINUM_DISCOUNT_PERCENT",
        ):
            for value in (Decimal("-0.01"), Decimal("100.01")):
                with self.subTest(field=field, value=value):
                    with self.assertRaises(ValidationError):
                        Settings(_env_file=None, **{field: value})

    def test_deposit_fee_must_leave_a_positive_user_credit(self):
        Settings(_env_file=None, WALLET_DEPOSIT_FEE_PERCENT=Decimal("99.999"))
        for value in (Decimal("-0.01"), Decimal("100"), Decimal("100.01")):
            with self.subTest(value=value):
                with self.assertRaises(ValidationError):
                    Settings(_env_file=None, WALLET_DEPOSIT_FEE_PERCENT=value)

    def test_vip_discount_may_be_one_hundred_percent(self):
        Settings(_env_file=None, VIP_SILVER_DISCOUNT_PERCENT=Decimal("100"))

    def test_referral_rewards_are_capped_at_half_the_fee_per_participant(self):
        Settings(_env_file=None, WALLET_REFERRAL_REWARD_PERCENT=Decimal("50"))
        for value in (Decimal("-0.01"), Decimal("50.01"), Decimal("100")):
            with self.subTest(value=value):
                with self.assertRaises(ValidationError):
                    Settings(_env_file=None, WALLET_REFERRAL_REWARD_PERCENT=value)

    def test_commission_must_be_positive_and_at_most_100_percent(self):
        for value in (Decimal("0"), Decimal("-1"), Decimal("100.01")):
            with self.subTest(value=value):
                with self.assertRaises(ValidationError):
                    Settings(_env_file=None, COMMISSION_PERCENT=value)

    def test_minimum_amounts_must_be_positive(self):
        for field in ("WALLET_MIN_DEPOSIT_TON", "WALLET_MIN_WITHDRAW_TON"):
            with self.subTest(field=field):
                with self.assertRaises(ValidationError):
                    Settings(_env_file=None, **{field: Decimal("0")})

    def test_gas_reserve_cannot_be_negative(self):
        with self.assertRaises(ValidationError):
            Settings(_env_file=None, GAS_RESERVE_TON=Decimal("-0.0001"))

    def test_step_timeout_must_be_positive(self):
        with self.assertRaises(ValidationError):
            Settings(_env_file=None, STEP_TIMEOUT_MINUTES=0)


if __name__ == "__main__":
    unittest.main()
