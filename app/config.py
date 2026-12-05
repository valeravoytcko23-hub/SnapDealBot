from decimal import Decimal, ROUND_UP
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
    WALLET_CUSTODY_ENABLED: bool = False
    PAYOUT_AUTOMATION_ENABLED: bool = False
    TON_HIGH_LEVEL_EVENTS_ENABLED: bool = False  # Unsafe legacy decoder; opt in only for isolated Testnet experiments

    COMMISSION_PERCENT: Decimal = Decimal("5.0")
    MIN_COMMISSION_TON: Decimal = Decimal("0.2")
    GAS_RESERVE_TON: Decimal = Decimal("0.15")
    STEP_TIMEOUT_MINUTES: int = 20

    AI_API_KEY: str = ""
    AI_BASE_URL: str = "https://api.proxyapi.ru/openai/v1"
    AI_MODEL: str = "gpt-4o-mini"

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
