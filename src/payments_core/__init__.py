"""Payments core: self-custodial crypto invoicing for Telegram bots.

The intended entry point for a bot is :class:`Payments` — one instance per bot,
pointed at that bot's own database::

    from payments_core import Payments, get_settings

    pay = Payments(get_settings()).init()
    pay.start_watcher()
    view = pay.create_invoice(user_id="42", chain="tron", amount="5.00")

Everything below that is still importable for code that needs finer control.
"""

from __future__ import annotations

# The single source of truth is pyproject.toml. Reading it back means an
# installed package and a source checkout agree, with no second place to forget.
try:  # pragma: no cover - trivial
    from importlib.metadata import version as _version

    __version__ = _version("payments-core")
except Exception:  # pragma: no cover - running from a tree with no dist metadata
    __version__ = "0.0.0.dev0"

from .config import CHAINS, ChainSpec, Settings, get_settings
from .keys import (
    MnemonicError,
    account_path,
    seed_fingerprint,
    xpub_from_mnemonic,
    xpubs_from_mnemonic,
)
from .money import AmountError, atoms_to_decimal, decimal_to_atoms, format_amount
from .service import SETTLED_STATUSES, Payments, PollResult

__all__ = [
    "CHAINS",
    "SETTLED_STATUSES",
    "AmountError",
    "ChainSpec",
    "MnemonicError",
    "Payments",
    "PollResult",
    "Settings",
    "__version__",
    "account_path",
    "atoms_to_decimal",
    "decimal_to_atoms",
    "format_amount",
    "get_settings",
    "seed_fingerprint",
    "xpub_from_mnemonic",
    "xpubs_from_mnemonic",
]
