# payments-core

Self-custodial USDT invoicing for Python bots — a library, not a service.

Give it an **xpub** and a **database**. It hands out payment addresses, watches
the chain, and tells you *exactly once* when the money arrived. It never holds a
spendable key, so a compromised bot cannot move a single atom.

```python
from payments_core import Payments, get_settings

pay = Payments(get_settings(
    db_url="sqlite:///./shop-bot.db",
    evm_xpub_bsc="xpub6DCoCpSuQZB2...",
)).init()

view = pay.create_invoice(user_id="42", chain="bsc", amount="9.99")
print(view.address, view.expected_human, view.status)
```

```text
0x9858EfFD232B4033E47d90003D41EC34EcaEda94 9.99 USDT pending
```

That is the whole integration. A watcher runs in a daemon thread, confirms the
payment on chain, and flips the invoice to `paid`.

## How it works

```text
  bot A ─┐                      ┌─> invoice + address ─> payer
         ├─> payments-core ─────┤
  bot B ─┘        │             └─> status polled by the bot
                  │
                  ├─ watcher ──> chain RPC (read-only, xpub only)
                  └─ sweeper ──> consolidation (xprv, separate host)
```

1. **Invoice** — derive a fresh address from your xpub (or lease a pre-activated
   one on Tron) and record the expected amount in atoms.
2. **Watch** — poll the chain for `Transfer` logs to your addresses. A transfer is
   recorded the moment it is seen, but credits nothing until it is past the
   chain's confirmation threshold.
3. **Credit** — recompute the invoice from its confirmed events. Idempotent by
   database constraint, not by watcher memory, so a restart or a replay changes
   nothing.
4. **Sweep** *(optional, separate host)* — consolidate settled addresses to your
   cold wallet.

## Why a library and not a service

There is no processor, no account balance, no payout request, and no third party
holding funds between the payer and you. Money moves from the payer straight to
an address you control, and the only software in between is this package reading
a public chain.

Two bots is not "scale". The reason to share one core is that address derivation,
confirmation counting, reorg handling and exactly-once crediting are the code
that *loses money* when it is wrong, and you do not want two drifting copies of
it.

## Supported chains

| Chain | Asset | Decimals | Confirmations | Address strategy |
|---|---|---|---|---|
| Tron | USDT TRC20 | 6 | 19 (~1 min) | pre-activated pool |
| BNB Smart Chain | USDT BEP20 | **18** | 25 | fresh per invoice |
| Polygon | USDT | 6 | 64 | fresh per invoice |
| Ethereum | USDT ERC20 | 6 | 12 | fresh per invoice |

!!! warning "BEP20 USDT is 18 decimals"
    Every other USDT is 6. This is set per chain in the registry and asserted in
    the test suite; getting it wrong misprices every BSC invoice by twelve orders
    of magnitude. Run `payments-core doctor` and it reads `decimals()` off the
    real contract to prove the config matches.

`PAYMENTS_NETWORK=testnet` swaps the whole registry for test chains. See
[Testing on a testnet](testnet.md).

## Where to go next

<div class="grid cards" markdown>

-   **[Install](install.md)**

    `pip install payments-core`. Five runtime dependencies, no web3.

-   **[Quickstart](quickstart.md)**

    Seed → xpubs → database → invoice, in ten minutes.

-   **[Python API](api.md)**

    Every method on `Payments`, plus the lower-level modules.

-   **[Going live](going-live.md)**

    The checklist before real money touches it.

</div>

## What is deliberately not here

- **No hot-key signing.** The sweeper's broadcast raises by design. Wiring an
  xprv into the same host that runs a public bot puts spendable funds behind a
  webhook. See the [operations guide](OPERATIONS.md) for the intended split.
- **No HTTP gateway.** It is an importable package. Promote it to a service when
  a non-Python consumer actually exists.
- **No custody, no multi-tenant onboarding, no KYC.** That is a different product
  with a different risk profile.

## Security

This library is watch-only by construction, and that is a design commitment
rather than a current limitation — see the [security policy](security.md) for the
full list and the private disclosure process.
