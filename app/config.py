from decimal import Decimal, ROUND_UP
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    BOT_TOKEN: str = ""
    BOT_USERNAME: str = "SnapDealBot"
    WEBAPP_URL: str = "http://localhost:8000"
    CORS_ALLOWED_ORIGINS: str = ""
    # Preserve the existing one-day acceptance window unless deployment config overrides it.
    TELEGRAM_INIT_DATA_MAX_AGE_SECONDS: int = 86400

    DATABASE_URL: str = ""

    TON_NETWORK: str = "mainnet"  # mainnet or testnet
    TONAPI_KEY: str = ""
    ESCROW_MNEMONIC: str = ""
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
    MAINNET_CHAIN_EVENT_PROCESSING_ENABLED: bool = False

    # Deal price <= threshold: 5% with a 0.5 TON minimum.
    COMMISSION_PERCENT: Decimal = Decimal("5.0")
    MIN_COMMISSION_TON: Decimal = Decimal("0.5")
    # Deal price strictly above threshold: 7%, without the lower-tier minimum.
    LARGE_DEAL_COMMISSION_THRESHOLD_TON: Decimal = Decimal("300")
    LARGE_DEAL_COMMISSION_PERCENT: Decimal = Decimal("7")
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
        if price <= 0:
            raise ValueError("Deal price must be positive")

        if price > self.LARGE_DEAL_COMMISSION_THRESHOLD_TON:
            commission_percent = self.LARGE_DEAL_COMMISSION_PERCENT
            fee = (price * commission_percent / Decimal("100")).quantize(
                Decimal("0.0001"), rounding=ROUND_UP
            )
        else:
            commission_percent = self.COMMISSION_PERCENT
            raw_fee = (price * commission_percent / Decimal("100")).quantize(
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
