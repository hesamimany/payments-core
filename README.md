# payments-core

Self-custodial USDT invoicing for Python bots — a library, not a service.

Give it an xpub and a database; it hands out payment addresses, watches the chain
and tells you exactly once when the money arrived. It never holds a spendable key.

A bot asks for an invoice; the payer sends USDT on-chain to an address that
belongs to *your* wallet; a watcher confirms it; the bot grants access. There is
no processor, no account balance, no payout request, and no third party holding
funds between the payer and you.

```
  bot A ─┐                      ┌─> invoice + address ─> payer
         ├─> payments-core ─────┤
  bot B ─┘        │             └─> status polled by the bot
                  │
                  ├─ watcher ──> chain RPC (read-only, xpub only)
                  └─ sweeper ──> consolidation (xprv, separate host)
```

## Why one core and not per-bot code

Two bots is not "scale". The reason to share is that address derivation,
confirmation counting, reorg handling and exactly-once crediting are the code
that loses money when it is wrong, and you do not want two drifting copies of
it. The bots stay thin: create invoice, poll status, grant access.

## Supported chains

| Chain | Asset | Decimals | Confirmations | Address strategy |
|---|---|---|---|---|
| Tron | USDT TRC20 | 6 | 19 (~1 min) | pre-activated pool |
| BNB Smart Chain | USDT BEP20 | **18** | 25 | fresh per invoice |
| Polygon | USDT | 6 | 64 | fresh per invoice |
| Ethereum | USDT ERC20 | 6 | 12 | fresh per invoice |

EVM chains share one address space, so adding a fourth EVM chain is a config
entry plus an RPC URL. Only Tron is a genuinely separate integration.

`PAYMENTS_NETWORK=testnet` swaps the whole registry for test chains — Tron Nile
and BSC testnet have a canonical test USDT; Sepolia and Amoy do not, so a chain
enabled there must be given its own contract or startup is refused. Decimals and
confirmation counts are identical across networks so the testnet rung exercises
the same arithmetic. Run `payments-core doctor` to verify a profile end to end.

> BEP20 USDT uses **18** decimals while every other USDT uses 6. This is set per
> chain in `config.py` and asserted in `tests/test_adapters.py`. Getting it wrong
> misprices every BSC invoice by 12 orders of magnitude.

## Install

It is a plain Python library: install it into any bot's environment and import
it. Runtime dependencies are `sqlalchemy`, `httpx`, `pydantic`,
`pydantic-settings` and `bip-utils` — nothing else. No web3, no eth-account, no
Solidity toolchain.

```bash
pip install payments-core            # or: uv pip install payments-core
```

Python 3.11+. SQLite by default; PostgreSQL via `pip install "payments-core[postgres]"`.

## Three things, in order

### 1. Turn your seed into xpubs (once, offline)

The library is watch-only: it holds an xpub and cannot spend. Get that xpub from
the seed you wrote down, once, on a machine you trust:

```bash
payments-core keys
# Paste your BIP39 seed phrase and press Enter.
#
# master fingerprint 73c5da0a  (compare this with your wallet)
# # tron
# PAYMENTS_TRON_XPUB=xpub6D1AabNHCupei...
# # bsc, ethereum, polygon
# PAYMENTS_EVM_XPUB_BSC=xpub6DCoCpSuQZB2...
```

It reads the phrase from stdin — never argv, so it never lands in your shell
history — and writes nothing to disk. The fingerprint is there so you can confirm
you pasted the right seed without printing it.

Or in code:

```python
from payments_core import xpubs_from_mnemonic

xpubs = xpubs_from_mnemonic("your twelve words ...")   # m/44'/<coin>'/0'
xpubs["tron"], xpubs["bsc"]
```

**Never put the seed in the bot's config.** The library refuses a seed phrase
pasted into an xpub setting, because that is a drained wallet, not a typo.

### 2. Point it at a database

Its own database, one per bot. `Payments.init()` creates the tables; nothing else
to set up.

```python
from payments_core import Payments, get_settings

pay = Payments(get_settings(
    db_url="sqlite:///./shop-bot.db",     # or postgresql+psycopg://...
    evm_xpub_bsc="xpub6DCoCpSuQZB2...",
)).init()
```

Every setting is also an environment variable (`PAYMENTS_DB_URL`,
`PAYMENTS_EVM_XPUB_BSC`, …), so `get_settings()` with no arguments works too —
see `.env.example`.

### 3. Create invoices and watch for payment

```python
pay.start_watcher()      # daemon thread inside the bot process

view = pay.create_invoice(user_id="42", chain="bsc", amount="9.99")
print(view.address, view.expected_human, view.status)
```

That is the whole integration. Prefer a separate watcher process? Run
`payments-core watch` instead and skip `start_watcher()`.

Before taking real money, run the preflight — it verifies the endpoint is the
network you think it is and that the token reports the decimals you expect:

```bash
payments-core doctor
```

## Bots use it like this

One bot = one database = one `Payments` instance. That is the whole contract:

```python
from payments_core import Payments, get_settings

pay = Payments(get_settings()).init()   # own DB, own bot_id, own namespace
pay.start_watcher()                     # daemon thread inside the bot process

# in a handler (do DB work off the event loop)
view = await asyncio.to_thread(
    pay.create_invoice, user_id=str(user.id), chain="tron", amount="9.99"
)
await message.answer(
    f"Send exactly {view.expected_human} {view.asset} to:\n`{view.address}`"
)

# poll, or react however you like
if pay.view(view.id).status == "paid":
    grant_access(user.id)
```

`Payments` also gives you `open_invoices()`, `cancel()`, `audit()`,
`seed_pool()`, `poll_once()` and `stop_watcher()`. `examples/aiogram_bot.py` is a
complete bot built on it.

### Several bots, one xpub

Each bot has its own database, so each bot's lease table starts empty — and each
bot derives index 0, which on a shared xpub is **the same address**. Both watchers
then see the same transfer and one payment settles an invoice in both databases.

```bash
PAYMENTS_BOT_ID=shop     PAYMENTS_DERIVATION_OFFSET=0
PAYMENTS_BOT_ID=games    PAYMENTS_DERIVATION_OFFSET=100000
```

Give every bot a disjoint block. `payments-core doctor` prints the namespace and
warns on the default; the watcher logs it on every start. See
`docs/OPERATIONS.md` for the full rule (and the stronger option: one account xpub
per bot).

## Layout

```
src/payments_core/
  config.py       chain registry (decimals, contracts, confirmations) + settings
  money.py        integer atom arithmetic; floats are refused
  db.py           engine/session, AtomAmount type, SQLite WAL + BEGIN IMMEDIATE
  models.py       invoice, payment_event, address_lease, chain_cursor, audit_log
  derivation.py   xpub -> address (BIP44); no private key ever needed
  chains/         evm.py (eth_getLogs), tron.py (Tronscan feed + TronGrid receipts)
  invoices.py     create / expire / cancel / view
  ledger.py       crediting, confirmation gating, reorg rollback
  service.py      Payments: the per-bot facade (own DB, own bot_id, watcher thread)
  watcher.py      the polling loop
  sweeper.py      threshold consolidation (signing deliberately not shipped)
  cli.py          operator commands
```

## Operator commands

```bash
payments-core doctor                               # preflight: chain ids, decimals, one real scan
payments-core init-db
payments-core seed-pool --chain tron --count 10     # pre-activate Tron addresses
payments-core create-invoice --chain bsc --amount 12.50
payments-core show <invoice-id>
payments-core audit --limit 50
payments-core watch                                # the long-running process
payments-core sweep --destination 0xYourWallet     # dry run by default
```

## Guarantees this code makes, and how they are enforced

| Guarantee | Mechanism | Test |
|---|---|---|
| A payment is credited at most once | `UNIQUE (chain, tx_id, log_index)` + `ON CONFLICT DO NOTHING` | `test_duplicate_transfer_is_never_credited_twice`, `test_replay_is_idempotent_on_every_backend` |
| No credit before confirmation | events below `spec.confirmations` stay `detected` | `test_below_confirmation_threshold_credits_nothing` |
| A payment seen early still settles | a known transfer's confirmations are refreshed and it is promoted | `test_a_known_transfer_is_promoted_when_it_gains_confirmations`, `test_a_payment_below_the_confirmation_window_credits_nothing` |
| A reorged payment is un-credited | block-hash re-verification, credit recomputed from surviving events | `test_reorg_rollback_reverses_the_credit`, `test_a_real_reorg_reverses_a_credited_payment` |
| Two invoices never share an address | row-locked lease allocation | `test_concurrent_invoices_never_share_an_address` |
| Atom precision is exact past 2^63 | `AtomAmount` stores canonical decimal strings | `test_atoms_past_int64_round_trip_exactly` |
| An RPC outage is not "no payments" | adapters raise `ChainError`; the loop logs and retries | `test_evm_rpc_error_raises_not_returns_empty` |
| The default endpoint can actually serve the scan | every shipped `PAYMENTS_RPC_*` answers a real watcher pass; a refused range is narrowed, then raised | `test_live_mainnet_default_rpc_serves_a_watcher_scan` |
| A network switch cannot re-point a live invoice | the invoice records its network; specs resolve from it | `test_a_network_switch_never_re_points_an_existing_invoice` |
| Two EVM chains on one xpub work | leases are unique per (network, chain, address) | `test_same_xpub_on_two_evm_chains_does_not_collide` |
| A cancelled invoice frees its address | release matches the lease's `invoice_id`, not a case-folded address | `test_cancelling_an_evm_invoice_releases_its_address` |
| Dust cannot settle an invoice | `PAYMENTS_MIN_CREDIT_USDT` floor, converted per chain and capped by the invoice | `test_dust_does_not_settle_an_invoice`, `test_a_one_atom_transfer_cannot_settle_a_bsc_invoice` |
| Thresholds mean the same amount on every chain | whole-unit settings converted through `spec.decimals`; the old `*_ATOMS` names are rejected at startup | `test_the_same_amount_becomes_different_atoms_per_chain`, `test_atom_denominated_settings_are_rejected_with_a_pointer` |
| A look-alike token is not money | contract address compared against the registry | `test_tron_ignores_other_token_contracts` |
| Bots cannot spend | only xpubs are loaded; no signing code in the package | `test_derivation.py` |

## What is deliberately not here

* **No hot-key signing.** `sweeper._broadcast` raises by design. Wiring an xprv
  into the same host that runs two public bots puts spendable funds behind a
  Telegram webhook. See `docs/OPERATIONS.md` for the intended split.
* **No HTTP gateway.** It is an importable package. Promote it to a service when
  a non-Python consumer actually exists.
* **No multi-tenant merchant onboarding, no custody, no KYC.** That is a
  different product with a different risk profile.

## Tests

Three rungs. Each catches a class the one below cannot, and each has found a real
bug in this repository.

```bash
# L0 — offline, deterministic. Every commit.
.venv/bin/python -m pytest tests/ -q

# L0 on PostgreSQL as well (the atom round-trip past 2**63 differs per backend)
PAYMENTS_TEST_PG_URL=postgresql+psycopg://payments:pw@127.0.0.1:55420/payments \
  .venv/bin/python -m pytest tests/ -q

# L1 — a local anvil devnet with a real token contract. Real transfers, real
# logs, and a real reorg you can order on demand. See "The devnet" below.
./tests/devnet/up.sh
PAYMENTS_DEVNET_RPC=http://127.0.0.1:8545 \
  .venv/bin/python -m pytest tests/test_devnet.py -q

# L2 — read-only probes of the public testnets, plus one full invoice settlement
# on Tron Nile bound to an address that really received USDT.
PAYMENTS_LIVE=1 .venv/bin/python -m pytest tests/test_live.py -q
```

The `live` suite exists because a fixture that invents a field the API does not
return keeps the mocked suite green over a dead adapter. That is not
hypothetical: TronGrid stopped returning a per-transfer `block`, every real
transfer was dropped, and the mocked tests passed. Never delete these.

### The devnet

`tests/devnet/` holds a throwaway ERC20 (`MockUSDT.sol`) whose `decimals` is a
constructor argument, so one compiled artifact stands in for 6-decimal USDT and
18-decimal BEP20 USDT. The compiled artifact is committed — the suite needs no
Solidity compiler — and regenerated with:

```bash
SOLC=./solc .venv/bin/python tests/devnet/build_mock_token.py
```

What only this rung can prove:

* **A reorg.** `evm_snapshot` / `evm_revert` removes a credited block and lets the
  height be re-occupied by different content. `test_a_real_reorg_reverses_a_credited_payment`
  asserts the invoice goes `paid -> pending` and the event becomes `orphaned`.
  You cannot order a shallow reorg on BSC.
* **A payment seen before it is confirmed.** The watcher polls every 15s while
  BSC needs 25 blocks, so it always sees a payment early. This rung is what
  caught `apply_transfers` skipping an already-recorded transfer, which left the
  event `detected` forever and the invoice `pending` with the money on chain.
* **Both decimal widths from the same bytecode**, and an exact amount down to the
  atom, which no faucet will give you.
* **Two transfers in one transaction** (`transferTwo`), which is the batch-payment
  shape that `log_index` exists to keep distinct.

## Before you take real money

Read `docs/OPERATIONS.md` and `docs/THREAT-MODEL.md`, then run the whole flow on
Tron Nile and BSC testnet with worthless tokens. A first real payment should be
small, and you should reconcile it by hand against the block explorer.

## License

MIT
