"""Minimal aiogram 3 bot wired to payments-core.

This is the whole per-bot surface: create an invoice, show it, poll its status,
grant access. Everything money-shaped lives in the package.

One bot = one database = one ``Payments`` instance. Run it like:

    BOT_TOKEN=... \\
    PAYMENTS_BOT_ID=shop-bot \\
    PAYMENTS_DERIVATION_OFFSET=0 \\
    PAYMENTS_DB_URL=sqlite:///./shop-bot.db \\
    PAYMENTS_TRON_XPUB=xpub6... \\
    python examples/aiogram_bot.py

If you run a second bot against the same xpub, give it a **different**
``PAYMENTS_DERIVATION_OFFSET`` (or its own xpub). Two bots that share an xpub and
an offset derive the same addresses, and one payment settles an invoice in both
databases.

The polling below is deliberately dumb — one task per open invoice. At low volume
that is fine and it keeps the example readable. The watcher, which is the part
that actually decides whether money arrived, is a background thread started once.
"""

from __future__ import annotations

import asyncio
import logging
import os

from aiogram import Bot, Dispatcher, F
from aiogram.filters import Command
from aiogram.types import Message

from payments_core import Payments, get_settings

logging.basicConfig(level=logging.INFO)
log = logging.getLogger("bot")

CHAIN = "tron"  # must have PAYMENTS_TRON_XPUB set
PRICE = "5.00"  # USDT
POLL_SECONDS = 10

# settings carries bot_id, the database, the network and the address namespace.
pay = Payments(get_settings()).init()

bot = Bot(token=os.environ["BOT_TOKEN"])
dp = Dispatcher()

_background: set[asyncio.Task] = set()


async def _watch_invoice(sent: Message, invoice_id: str) -> None:
    """Poll until settled or closed, editing the message in place."""
    for _ in range(360):  # ~1 hour at 10s
        view = await asyncio.to_thread(pay.view, invoice_id)
        if view is None:
            return
        if view.status in {"paid", "overpaid"}:
            await sent.edit_text(
                f"✅ Payment received ({view.received_human} USDT).\n"
                f"Access granted — invoice `{view.id}`",
                parse_mode="Markdown",
            )
            log.info("credited invoice %s", invoice_id)
            return
        if view.status in {"expired", "cancelled"}:
            await sent.edit_text(
                f"⌛ Invoice `{view.id}` is {view.status}. Use /buy to create a new one.",
                parse_mode="Markdown",
            )
            return
        await asyncio.sleep(POLL_SECONDS)

    await sent.edit_text(f"Invoice `{invoice_id}` timed out.", parse_mode="Markdown")


@dp.message(Command("buy"))
async def buy(message: Message) -> None:
    user = message.from_user
    if user is None:  # a channel post, not a user
        await message.answer("Send this in a private chat so I can track your invoice.")
        return
    view = await asyncio.to_thread(
        pay.create_invoice,
        user_id=str(user.id),
        chain=CHAIN,
        amount=PRICE,
        reference="demo-access",
    )
    sent = await message.answer(
        f"Pay *{view.expected_human} USDT* ({CHAIN.upper()}) to:\n\n"
        f"`{view.address}`\n\n"
        f"Invoice `{view.id}`\n"
        f"Send the exact amount. The address expires in 30 minutes.",
        parse_mode="Markdown",
    )
    task = asyncio.create_task(_watch_invoice(sent, view.id))
    _background.add(task)
    task.add_done_callback(_background.discard)


@dp.message(F.text.regexp(r"^0x[a-fA-F0-9]{64}$|^[a-fA-F0-9]{64}$"))
async def reject_manual_txid(message: Message) -> None:
    """Never accept a user-supplied txid as proof of payment.

    The single most important anti-fraud rule at the bot layer: the chain
    watcher decides, not the user and not a screenshot.
    """
    await message.answer(
        "I verify payments from the blockchain directly, not from transaction IDs. "
        "Your invoice will update automatically once the transfer confirms."
    )


@dp.message(Command("start"))
async def start(message: Message) -> None:
    await message.answer(
        "Send /buy to purchase access.\nPayment is verified on-chain automatically."
    )


async def main() -> None:
    # The watcher runs in a daemon thread inside this process. It writes to the
    # same database the handlers use; SQLite runs in WAL mode with BEGIN
    # IMMEDIATE, so the two do not block each other into a deadlock.
    pay.start_watcher()
    try:
        await dp.start_polling(bot)
    finally:
        pay.stop_watcher()
        pay.close()


if __name__ == "__main__":
    asyncio.run(main())
