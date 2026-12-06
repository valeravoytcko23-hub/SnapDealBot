from decimal import Decimal, ROUND_UP
from pydantic import field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    BOT_TOKEN: str = ""
    BOT_USERNAME: str = "SnapDealBot"
    WEBAPP_URL: str = "http://localhost:8000"
    CORS_ALLOWED_ORIGINS: str = ""

    DATABASE_URL: str = ""

    TON_NETWORK: str = "testnet"  # Safe default; switch only during the approved Mainnet release
    TONAPI_KEY: str = ""
    ESCROW_MNEMONIC: str = ""
    # Public address shared with the API; private mnemonic stays in the worker.
    ESCROW_ADDRESS: str = ""
    FEE_WALLET: str = ""
    WALLET_DEPOSIT_ADDRESS: str = ""
    WALLET_DEPOSIT_FEE_PERCENT: Decimal = Decimal("0.5")
    WALLET_MIN_DEPOSIT_TON: Decimal = Decimal("10")
    WALLET_MIN_WITHDRAW_TON: Decimal = Decimal("1")
    WALLET_REFERRAL_REWARD_PERCENT: Decimal = Decimal("10")
    VIP_SILVER_DISCOUNT_PERCENT: Decimal = Decimal("5")
    VIP_GOLD_DISCOUNT_PERCENT: Decimal = Decimal("10")
    VIP_PLATINUM_DISCOUNT_PERCENT: Decimal = Decimal("15")
    ADMIN_TG_IDS: str = ""
    # JSON object: {"telegram_user_id":["finance","disputes","support","operator"]}.
    # ADMIN_TG_IDS entries retain full superadmin access for backwards compatibility.
    ADMIN_ROLE_MAP: str = "{}"
    NFT_ALLOWED_COLLECTIONS: str = ""
    NFT_REQUIRE_VERIFIED: bool = False
    # Withdrawals at or above this amount require two distinct finance admins.
    HIGH_VALUE_WITHDRAWAL_THRESHOLD_TON: Decimal = Decimal("10")
    WALLET_CUSTODY_ENABLED: bool = False
    PAYOUT_AUTOMATION_ENABLED: bool = False
    TON_HIGH_LEVEL_EVENTS_ENABLED: bool = False  # Unsafe legacy decoder; opt in only for isolated Testnet experiments

    @field_validator("WALLET_DEPOSIT_FEE_PERCENT")
    @classmethod
    def validate_wallet_deposit_fee_percent(cls, value: Decimal) -> Decimal:
        # A 100% fee would accept deposits while crediting the user zero TON.
        if not Decimal("0") <= value < Decimal("100"):
            raise ValueError("WALLET_DEPOSIT_FEE_PERCENT must be at least 0 and below 100")
        return value

    @field_validator(
        "VIP_SILVER_DISCOUNT_PERCENT",
        "VIP_GOLD_DISCOUNT_PERCENT",
        "VIP_PLATINUM_DISCOUNT_PERCENT",
    )
    @classmethod
    def validate_wallet_percentages(cls, value: Decimal) -> Decimal:
        if not Decimal("0") <= value <= Decimal("100"):
            raise ValueError("Wallet fee and VIP percentages must be between 0 and 100")
        return value

    @field_validator("HIGH_VALUE_WITHDRAWAL_THRESHOLD_TON")
    @classmethod
    def validate_high_value_withdrawal_threshold(cls, value: Decimal) -> Decimal:
        if value <= 0:
            raise ValueError("HIGH_VALUE_WITHDRAWAL_THRESHOLD_TON must be positive")
        return value

    @field_validator("WALLET_REFERRAL_REWARD_PERCENT")
    @classmethod
    def validate_referral_reward_percent(cls, value: Decimal) -> Decimal:
        # A completed deal can reward both buyer and seller referrals.
        # Cap each reward at 50% so combined rewards cannot exceed the deal fee.
        if not Decimal("0") <= value <= Decimal("50"):
            raise ValueError("WALLET_REFERRAL_REWARD_PERCENT must be between 0 and 50")
        return value

    @field_validator("COMMISSION_PERCENT", "LARGE_DEAL_COMMISSION_PERCENT")
    @classmethod
    def validate_commission_percent(cls, value: Decimal) -> Decimal:
        if not Decimal("0") < value <= Decimal("100"):
            raise ValueError("COMMISSION_PERCENT must be greater than 0 and at most 100")
        return value

    @field_validator("WALLET_MIN_DEPOSIT_TON", "WALLET_MIN_WITHDRAW_TON", "MIN_COMMISSION_TON", "LARGE_DEAL_COMMISSION_THRESHOLD_TON")
    @classmethod
    def validate_positive_financial_amounts(cls, value: Decimal) -> Decimal:
        if value <= 0:
            raise ValueError("Minimum wallet amounts and minimum commission must be positive")
        return value

    @field_validator("GAS_RESERVE_TON")
    @classmethod
    def validate_gas_reserve(cls, value: Decimal) -> Decimal:
        if value < 0:
            raise ValueError("GAS_RESERVE_TON cannot be negative")
        return value

    @field_validator("STEP_TIMEOUT_MINUTES")
    @classmethod
    def validate_step_timeout(cls, value: int) -> int:
        if value <= 0:
            raise ValueError("STEP_TIMEOUT_MINUTES must be positive")
        return value

    COMMISSION_PERCENT: Decimal = Decimal("5.0")
    MIN_COMMISSION_TON: Decimal = Decimal("0.5")
    LARGE_DEAL_COMMISSION_THRESHOLD_TON: Decimal = Decimal("300")
    LARGE_DEAL_COMMISSION_PERCENT: Decimal = Decimal("7")
    GAS_RESERVE_TON: Decimal = Decimal("0.15")
    STEP_TIMEOUT_MINUTES: int = 20

    AI_API_KEY: str = ""
    AI_BASE_URL: str = "https://api.proxyapi.ru/openai/v1"
    AI_MODEL: str = "gpt-4o-mini"

    @model_validator(mode="after")
    def validate_runtime_safety(self):
        network = self.TON_NETWORK.strip().lower()
        if network not in {"testnet", "mainnet"}:
            raise ValueError("TON_NETWORK must be either testnet or mainnet")
        if network == "mainnet" and self.TON_HIGH_LEVEL_EVENTS_ENABLED:
            raise ValueError("TON_HIGH_LEVEL_EVENTS_ENABLED is forbidden on Mainnet")
        if self.PAYOUT_AUTOMATION_ENABLED and not self.WALLET_CUSTODY_ENABLED:
            raise ValueError("PAYOUT_AUTOMATION_ENABLED requires WALLET_CUSTODY_ENABLED")
        if self.PAYOUT_AUTOMATION_ENABLED and not self.FEE_WALLET.strip():
            raise ValueError("PAYOUT_AUTOMATION_ENABLED requires FEE_WALLET")
        if self.WALLET_CUSTODY_ENABLED and not self.ESCROW_ADDRESS.strip():
            raise ValueError("WALLET_CUSTODY_ENABLED requires ESCROW_ADDRESS")
        return self

    @property
    def tonapi_base_url(self) -> str:
        if self.TON_NETWORK.lower() == "testnet":
            return "https://testnet.tonapi.io"
        return "https://tonapi.io"

    @property
    def tonviewer_base_url(self) -> str:
        if self.TON_NETWORK.lower() == "testnet":
            return "https://testnet.tonviewer.com"
        return "https://tonviewer.com"

    def calculate_deal_amounts(self, price_ton: Decimal) -> dict[str, Decimal]:
        price = Decimal(str(price_ton)).quantize(Decimal("0.0001"))
        if price <= 0:
            raise ValueError("Deal price must be positive")

        if price > self.LARGE_DEAL_COMMISSION_THRESHOLD_TON:
            fee = (price * self.LARGE_DEAL_COMMISSION_PERCENT / Decimal("100")).quantize(
                Decimal("0.0001"), rounding=ROUND_UP
            )
        else:
            raw_fee = (price * self.COMMISSION_PERCENT / Decimal("100")).quantize(
                Decimal("0.0001"), rounding=ROUND_UP
            )
            fee = max(raw_fee, self.MIN_COMMISSION_TON)

        gas = self.GAS_RESERVE_TON
        total_buyer = (price + fee + gas).quantize(Decimal("0.0001"))
        return {
            "price_ton": price,
            "fee_ton": fee,
            "gas_reserve_ton": gas,
            "total_buyer_ton": total_buyer,
        }


settings = Settings()
