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

__version__ = "0.1.0"

from .config import CHAINS, ChainSpec, Settings, get_settings
from .money import AmountError, atoms_to_decimal, decimal_to_atoms, format_amount
from .service import SETTLED_STATUSES, Payments, PollResult

__all__ = [
    "CHAINS",
    "SETTLED_STATUSES",
    "AmountError",
    "ChainSpec",
    "Payments",
    "PollResult",
    "Settings",
    "__version__",
    "atoms_to_decimal",
    "decimal_to_atoms",
    "format_amount",
    "get_settings",
]
