"""Payments core: self-custodial crypto invoicing for Telegram bots."""

from __future__ import annotations

__version__ = "0.1.0"

from .config import CHAINS, ChainSpec, Settings, get_settings
from .money import AmountError, atoms_to_decimal, decimal_to_atoms, format_amount

__all__ = [
    "CHAINS",
    "AmountError",
    "ChainSpec",
    "Settings",
    "__version__",
    "atoms_to_decimal",
    "decimal_to_atoms",
    "format_amount",
    "get_settings",
]
