"""Chain registry and runtime settings.

The registry is the single source of truth for per-chain constants. Two of them
are load-bearing and easy to get wrong:

* ``decimals`` — USDT is 6 decimals on Ethereum/Polygon/Tron but **18** on BSC.
  Getting this wrong misprices every invoice by 12 orders of magnitude.
* ``contract`` — the canonical token contract. Anything else arriving at an
  invoice address is not your money and must never be credited.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal

from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

ChainKind = Literal["evm", "tron"]
AddressStrategy = Literal["fresh", "pool"]


@dataclass(frozen=True, slots=True)
class ChainSpec:
    """Immutable per-chain constants."""

    key: str
    kind: ChainKind
    coin_index: int
    decimals: int
    contract: str
    confirmations: int
    address_strategy: AddressStrategy
    native_symbol: str
    label: str
    asset: str = "USDT"
    # Widest eth_getLogs range the default endpoint accepts. Public endpoints
    # differ by orders of magnitude here (one advertises 50 blocks), and a
    # width that is merely slow on one chain is rejected outright on another.
    # Unused for Tron, which pages an address feed instead of scanning ranges.
    max_block_range: int = 1000

    @property
    def atom_scale(self) -> int:
        return 10**self.decimals


CHAINS: dict[str, ChainSpec] = {
    # TRC20. 19 confirmations (~1 min at 3s blocks) is the exchange norm.
    # Addresses must be activated before they can *send*; hence a pre-activated
    # pool rather than fresh derivation per invoice.
    "tron": ChainSpec(
        key="tron",
        kind="tron",
        coin_index=195,
        decimals=6,
        contract="TR7NHqjeKQxGTCi8q8ZY4pL8otSzgjLj6t",
        confirmations=19,
        address_strategy="pool",
        native_symbol="TRX",
        label="Tron (TRC20)",
    ),
    # BEP20 USDT is 18 decimals — the classic footgun.
    # BSC's default endpoint caps a query by *result count* (20000), not by
    # block count, so a catch-up scan can be refused even at a modest width.
    # The adapter narrows on that error; 1000 is the width the endpoint accepts
    # for a normally filtered query, measured rather than guessed.
    "bsc": ChainSpec(
        key="bsc",
        kind="evm",
        coin_index=60,
        decimals=18,
        contract="0x55d398326f99059fF775485246999027B3197955",
        confirmations=25,
        address_strategy="fresh",
        native_symbol="BNB",
        label="BNB Smart Chain (BEP20)",
        max_block_range=1000,
    ),
    "polygon": ChainSpec(
        key="polygon",
        kind="evm",
        coin_index=60,
        decimals=6,
        contract="0xc2132D05D31c914a87C6611C10748AEb04B58e8F",
        confirmations=64,
        address_strategy="fresh",
        native_symbol="POL",
        label="Polygon (ERC20)",
        max_block_range=3000,
    ),
    # Mainnet gas makes small tickets uneconomic for the payer. Keep it off
    # unless someone actually needs it.
    "ethereum": ChainSpec(
        key="ethereum",
        kind="evm",
        coin_index=60,
        decimals=6,
        contract="0xdAC17F958D2ee523a2206206994597C13D831ec7",
        confirmations=12,
        address_strategy="fresh",
        native_symbol="ETH",
        label="Ethereum (ERC20)",
        max_block_range=2000,
    ),
}


class Settings(BaseSettings):
    """Runtime configuration. Secrets live in env / .env, never in the repo."""

    model_config = SettingsConfigDict(
        env_prefix="PAYMENTS_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    db_url: str = "sqlite:///./payments.db"

    # Watch-only public keys (account level, m/44'/coin'/0').
    evm_xpub_bsc: str | None = None
    evm_xpub_polygon: str | None = None
    evm_xpub_ethereum: str | None = None
    tron_xpub: str | None = None

    # Signing keys — sweeper host only.
    evm_xprv_bsc: str | None = None
    evm_xprv_polygon: str | None = None
    tron_xprv: str | None = None

    # Chosen by probing eth_getLogs with the real contract filter, not by
    # reputation. bsc-dataseed.binance.org answers -32005 "limit exceeded" for
    # every range, and polygon-rpc.com answers 403 "tenant disabled" — both were
    # defaults here and both meant the watcher could never settle anything.
    rpc_bsc: str = "https://bsc-rpc.publicnode.com"
    rpc_polygon: str = "https://polygon-bor-rpc.publicnode.com"
    rpc_ethereum: str = "https://ethereum-rpc.publicnode.com"
    trongrid: str = "https://api.trongrid.io"
    trongrid_api_key: str | None = None
    # Tronscan carries the only per-transfer block number for Tron, so it is the
    # discovery feed. Nile: https://nileapi.tronscan.org
    tronscan: str = "https://apilist.tronscanapi.com"

    invoice_ttl_seconds: int = 1800
    grace_seconds: int = 3600
    underpay_tolerance_bps: int = 50
    overpay_tolerance_bps: int = 200

    sweep_threshold_atoms: int = 100_000_000  # 100 USDT at 6 decimals
    gas_tank_alert_atoms: int = 50_000_000_000_000_000
    min_credit_atoms: int = 1_000_000  # 1 USDT at 6 decimals; below = dust

    poll_interval_seconds: int = 15
    # Override the per-chain default from the registry. Leave unset unless an
    # endpoint needs something narrower: one global width is wrong for every
    # chain but one.
    evm_max_block_range: int | None = None
    reorg_check_depth: int = 64

    log_level: str = "INFO"

    @field_validator("db_url")
    @classmethod
    def _require_db_url(cls, v: str) -> str:
        if not v:
            raise ValueError("db_url must be set")
        return v

    def xpub_for(self, chain_key: str) -> str | None:
        spec = CHAINS[chain_key]
        if spec.kind == "tron":
            return self.tron_xpub
        return getattr(self, f"evm_xpub_{chain_key}", None)

    def xprv_for(self, chain_key: str) -> str | None:
        spec = CHAINS[chain_key]
        if spec.kind == "tron":
            return self.tron_xprv
        return getattr(self, f"evm_xprv_{chain_key}", None)

    def tronscan_for(self, chain_key: str) -> str:
        """Transfer-feed base URL. Only Tron has a separate feed host."""
        return self.tronscan

    def rpc_for(self, chain_key: str) -> str:
        spec = CHAINS[chain_key]
        if spec.kind == "tron":
            return self.trongrid
        return getattr(self, f"rpc_{chain_key}")

    def enabled_chains(self) -> list[str]:
        return [k for k in CHAINS if self.xpub_for(k)]


def get_settings(**overrides: Any) -> Settings:
    return Settings(**overrides)


__all__ = ["CHAINS", "ChainSpec", "Settings", "get_settings"]
