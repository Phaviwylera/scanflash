from decimal import Decimal
from pydantic import Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from typing import Literal


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="DPI_", env_file=".env", extra="ignore")
    rpc_url: str = ""
    api_token: str = ""
    db_path: str = "dpi.sqlite3"
    chain_id: int = 1
    token_in: str = "0xA0b86991c6218b36c1d19D4a2e9Eb0cE3606eB48"
    token_out: str = "0xC02aaA39b223FE8D0A0e5C4F27eAD9083C756Cc2"
    aave_pool: str = "0x87870Bca3F3fD6335C3F4ce8392D69350B4fA4E2"
    quoter_a: str = "0x61fFE014bA17989E743c5F6cB21bF9697530B21e"
    router_b: str = "0xd9e1cE17f2641f24aE83637ab66a2cca9C378B9F"
    fee_a: int = Field(500, gt=0, lt=2**24)
    loan: Decimal = Field(Decimal("10000"), gt=0)
    minimum_profit: Decimal = Field(Decimal("100"), gt=0)
    maximum_risk: Decimal = Field(Decimal("100"), gt=0)
    minimum_observations: int = Field(30, ge=30)
    quantile: Decimal = Field(Decimal("0.95"), gt=0, lt=1)
    max_age_seconds: int = Field(30, ge=1)
    gas_units: int = Field(300000, gt=0)
    builder_payment: Decimal = Field(Decimal("0"), ge=0)
    poll_seconds: int = Field(3, ge=1)
    # Optional exact executor simulation. Addresses must match deployed adapters.
    executor: str = ""
    operator: str = ""
    adapter_a: str = ""
    adapter_b: str = ""
    slippage_bps: int = Field(10, ge=0, lt=10000)
    eth_usd_feed: str = "0x5f4eC3Df9cbd43714FE2740f5E3616155c5b8419"
    token_usd_feed: str = "0x8fFfFfd4AfB6115b954Bd326cbe7B4BA576818f6"
    feed_max_age_seconds: int = Field(3600, ge=1)
    eth_feed_max_age_seconds: int = Field(3600, ge=1)
    routes_path: str = ""
    max_concurrency: int = Field(2, ge=1, le=8)
    execution_mode: Literal["shadow", "live"] = "shadow"
    signing_key: str = Field("", repr=False)
    max_daily_gas_eth: Decimal = Field(Decimal("0"), ge=0)
    max_gas_gwei: Decimal = Field(Decimal("0"), ge=0)
    max_loan_usd: Decimal = Field(Decimal("0"), ge=0)
    confirmations: int = Field(3, ge=1)
    drift_window: int = Field(100, ge=100)
    drift_alpha: float = Field(0.01, gt=0, lt=0.1)
    allow_pilot: bool = False
    submission_rpc_url: str = ""
    profit_recipient: str = ""
    strategy_timeout_seconds: int = Field(25, ge=1, le=120)
    mandate_path: str = ""
    signer_url: str = ""
    signer_token: str = Field("", repr=False)
    recovery_max_attempts: int = Field(5, ge=1, le=5)
    quarantine_seconds: int = Field(86400, ge=60)

    @model_validator(mode="after")
    def supported_chain(self):
        if self.chain_id != 1:
            raise ValueError("This adapter supports Ethereum Mainnet only")
        if self.token_in.lower() != "0xa0b86991c6218b36c1d19d4a2e9eb0ce3606eb48":
            raise ValueError("This cost adapter requires Mainnet USDC as token_in")
        return self
