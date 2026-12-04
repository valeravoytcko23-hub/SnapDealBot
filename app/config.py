from decimal import Decimal, ROUND_UP
from pydantic_settings import BaseSettings, SettingsConfigDict
class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore", case_sensitive=True)
    BOT_TOKEN: str = ""
    BOT_USERNAME: str = "SnapDealBot"
    WEBAPP_URL: str = "http://localhost:8000"
    DATABASE_URL: str = ""
    TON_NETWORK: str = "testnet"
    TONAPI_KEY: str = ""
    ESCROW_MNEMONIC: str = ""
    FEE_WALLET: str = ""
    COMMISSION_PERCENT: Decimal = Decimal("5.0")
    MIN_COMMISSION_TON: Decimal = Decimal("0.2")
    GAS_RESERVE_TON: Decimal = Decimal("0.15")
    STEP_TIMEOUT_MINUTES: int = 20
    AI_RELAY_URL: str = ""
    AI_RELAY_SECRET: str = ""
    AI_RELAY_MODEL: str = ""
    AI_RELAY_TIMEOUT_SECONDS: float = 35.0
    ENABLE_MAINNET_TRADING: bool = False
    ENABLE_AUTOMATIC_PAYOUTS: bool = False
    ENABLE_TELEGRAM_POLLING: bool = True
    @property
    def tonapi_base_url(self):
        return "https://testnet.tonapi.io" if self.TON_NETWORK.lower() == "testnet" else "https://tonapi.io"
    @property
    def tonviewer_base_url(self):
        return "https://testnet.tonviewer.com" if self.TON_NETWORK.lower() == "testnet" else "https://tonviewer.com"
    def calculate_deal_amounts(self, price_ton: Decimal):
        price = Decimal(str(price_ton)).quantize(Decimal("0.0001"))
        if price <= 0:
            raise ValueError("Deal price must be positive")
        raw_fee = (price * self.COMMISSION_PERCENT / Decimal("100")).quantize(Decimal("0.0001"), rounding=ROUND_UP)
        fee = max(raw_fee, self.MIN_COMMISSION_TON)
        gas = self.GAS_RESERVE_TON
        return {"price_ton": price, "fee_ton": fee, "gas_reserve_ton": gas, "total_buyer_ton": (price + fee + gas).quantize(Decimal("0.0001"))}
settings = Settings()
