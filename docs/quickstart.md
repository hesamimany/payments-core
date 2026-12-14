# Quickstart

Three steps: turn your seed into xpubs, point it at a database, create invoices.

## 1. Seed → xpubs (once, offline)

The library is watch-only — it holds an **xpub** and cannot spend. Get that xpub
from the seed phrase you wrote down, once, on a machine you trust:

```bash
payments-core keys
```

```text
Paste your BIP39 seed phrase and press Enter.
(It is read from stdin and never written anywhere.)

# master fingerprint 73c5da0a  (compare this with your wallet)
# account m/44'/<coin>'/0'

# tron
PAYMENTS_TRON_XPUB=xpub6D1AabNHCupeiLM65ZR9UStMhJ1vCpyV4XbZdyhMZBiJXALQtmn9p42VTQckoHVn8WNqS7dqnJokZHAHcHGoaQgmv8D45oNUKx6DZMNZBCd

# bsc, ethereum, polygon
PAYMENTS_EVM_XPUB_BSC=xpub6DCoCpSuQZB2jawqnGMEPS63ePKWkwWPH4TU45Q7LPXWuNd8TMtVxRrgjtEshuqpK3mdhaWHPFsBngh5GFZaM6si3yZdUsT8ddYM3PwnATt
```

The phrase is read from **stdin, never argv**, so it cannot land in your shell
history or in `ps` output. Nothing is written to disk. The fingerprint lets you
confirm you pasted the right seed without printing it.

All EVM chains share one derivation path (`m/44'/60'/…`), so one xpub serves BSC,
Polygon and Ethereum — an address is the same on every EVM chain. Tron has its
own (`m/44'/195'/…`).

!!! danger "Never put the seed in the bot's config"
    The library refuses a seed phrase pasted into an `*_XPUB` setting:

    ```text
    PAYMENTS_TRON_XPUB looks like a seed phrase, not an xpub. Never put a seed in
    the watcher's configuration. Run `payments-core keys` once on a trusted machine
    and paste the xpub it prints.
    ```

    A seed in an environment file is a drained wallet, not a typo.

Full detail, including account indices and hardware-wallet workflows, is in
[Seed → xpubs](seed-to-xpub.md).

## 2. Point it at a database

One database per bot. `init()` creates the tables.

```python
from payments_core import Payments, get_settings

pay = Payments(get_settings(
    db_url="sqlite:///./shop-bot.db",          # or postgresql+psycopg://...
    bot_id="shop",
    evm_xpub_bsc="xpub6DCoCpSuQZB2...",
)).init()
```

Every setting is also an environment variable (`PAYMENTS_DB_URL`,
`PAYMENTS_EVM_XPUB_BSC`, …), so `get_settings()` with no arguments reads `.env`
or the process environment.

```bash
# .env
PAYMENTS_DB_URL=sqlite:///./shop-bot.db
PAYMENTS_BOT_ID=shop
PAYMENTS_EVM_XPUB_BSC=xpub6DCoCpSuQZB2...
```

## 3. Create invoices and watch

```python
pay.start_watcher()      # daemon thread inside the bot process

view = pay.create_invoice(user_id="42", chain="bsc", amount="9.99")
print(view.address, view.expected_human, view.status)
```

```text
0x9858EfFD232B4033E47d90003D41EC34EcaEda94 9.99 USDT pending
```

Show `view.address` to the payer. Poll `pay.view(view.id).status` — or act on it
however you like — until it reads `paid`.

Prefer a separate process for the watcher? Run `payments-core watch` and skip
`start_watcher()`.

## A complete bot

That is genuinely all there is. This is a working aiogram 3 handler:

```python
import asyncio
from payments_core import Payments, get_settings

pay = Payments(get_settings()).init()
pay.start_watcher()

async def buy(message):
    user = message.from_user
    view = await asyncio.to_thread(
        pay.create_invoice, user_id=str(user.id), chain="bsc", amount="9.99"
    )
    await message.answer(
        f"Send exactly {view.expected_human} {view.asset} to:\n`{view.address}`"
    )

    for _ in range(360):                       # ~1 hour at 10s
        current = await asyncio.to_thread(pay.view, view.id)
        if current.status in {"paid", "overpaid"}:
            await message.answer("Payment received — access granted.")
            return
        if current.status in {"expired", "cancelled"}:
            await message.answer("Invoice expired. Send /buy for a new one.")
            return
        await asyncio.sleep(10)
```

Do DB work off the event loop (`asyncio.to_thread`) — the calls are synchronous.
`examples/aiogram_bot.py` in the repository is the fuller version.

## Before real money

```bash
payments-core doctor
```

It prints the resolved contract, endpoint and chain head per enabled chain,
verifies the endpoint's `chain_id` against the registry, reads `decimals()` off
the real contract, and runs one real `eth_getLogs` at the chain's own width. It
exits non-zero on any mismatch — including a testnet build pointed at a mainnet
endpoint, which is the expensive direction of that mistake.

Then follow [Going live](going-live.md). The one step people forget: **Tron
addresses must be pre-activated** before they can receive cleanly — see
[Tron addresses](chains.md#tron-addresses-need-activation).
