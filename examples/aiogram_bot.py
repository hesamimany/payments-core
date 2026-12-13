"""Minimal aiogram 3 bot wired to payments-core.

This is the entire per-bot surface area: create an invoice, poll its status,
grant access. Everything money-shaped lives in the shared package.

Run with:
    BOT_TOKEN=... PAYMENTS_DB_URL=sqlite:///./payments.db python examples/aiogram_bot.py

The polling here is deliberately dumb — one task per open invoice. At low volume
that is fine and it keeps the example readable. In production you would poll a
single shared list rather than one task per invoice.
"""

from __future__ import annotations

import asyncio
import logging
import os

from aiogram import Bot, Dispatcher, F
from aiogram.filters import Command
from aiogram.types import Message

from payments_core.config import get_settings
from payments_core.db import make_engine, make_session_factory
from payments_core.invoices import create_invoice, get_invoice, to_view
from payments_core.models import InvoiceStatus

logging.basicConfig(level=logging.INFO)
log = logging.getLogger("bot")

BOT_ID = "demo-bot"          # every row is tagged with this — multi-bot from day one
CHAIN = "tron"               # must have PAYMENTS_TRON_XPUB set
PRICE = "5.00"               # USDT
POLL_SECONDS = 10

settings = get_settings()
engine = make_engine(settings.db_url)
Sessions = make_session_factory(engine)

bot = Bot(token=os.environ["BOT_TOKEN"])
dp = Dispatcher()


def _create(user_id: str) -> tuple[str, str, str]:
    """Blocking DB work, called via asyncio.to_thread."""
    with Sessions() as session:
        invoice = create_invoice(
            session,
            settings,
            bot_id=BOT_ID,
            user_id=user_id,
            chain=CHAIN,
            amount=PRICE,
            reference="demo-access",
        )
        view = to_view(session, invoice)
        return view.id, view.address, view.expected_human


def _status(invoice_id: str) -> tuple[str, str]:
    with Sessions() as session:
        invoice = get_invoice(session, invoice_id)
        if invoice is None:
            return "unknown", "0"
        view = to_view(session, invoice)
        return view.status, view.received_human


SETTLED = {InvoiceStatus.PAID.value, InvoiceStatus.OVERPAID.value}
_background: set[asyncio.Task] = set()  # keeps watcher tasks alive


async def _watch_invoice(message: Message, invoice_id: str, sent: Message) -> None:
    """Poll until settled or expired, editing the message in place."""
    for _ in range(360):  # ~1 hour at 10s
        status, received = await asyncio.to_thread(_status, invoice_id)
        if status in SETTLED:
            await sent.edit_text(
                f"✅ Payment received ({received} USDT).\nAccess granted — invoice `{invoice_id}`",
                parse_mode="Markdown",
            )
            log.info("credited invoice %s for user %s", invoice_id, message.from_user.id)
            return
        if status in (InvoiceStatus.EXPIRED.value, InvoiceStatus.CANCELLED.value):
            await sent.edit_text(
                f"⌛ Invoice `{invoice_id}` is {status}. Use /buy to create a new one.",
                parse_mode="Markdown",
            )
            return
        await asyncio.sleep(POLL_SECONDS)

    await sent.edit_text(f"Invoice `{invoice_id}` timed out.", parse_mode="Markdown")


@dp.message(Command("buy"))
async def buy(message: Message) -> None:
    invoice_id, address, amount = await asyncio.to_thread(
        _create, str(message.from_user.id)
    )
    sent = await message.answer(
        f"Pay *{amount} USDT* (TRC20) to:\n\n`{address}`\n\n"
        f"Invoice `{invoice_id}`\n"
        f"Send the exact amount. The address expires in 30 minutes.",
        parse_mode="Markdown",
    )
    task = asyncio.create_task(_watch_invoice(message, invoice_id, sent))
    _background.add(task)
    task.add_done_callback(_background.discard)


@dp.message(F.text.regexp(r"^0x[a-fA-F0-9]{64}$|^[a-fA-F0-9]{64}$"))
async def reject_manual_txid(message: Message) -> None:
    """Never accept a user-supplied txid as proof of payment.

    This is the single most important anti-fraud rule at the bot layer: the
    chain watcher decides, not the user and not a screenshot.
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
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
