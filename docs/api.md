# Python API

The intended entry point is `Payments` — one instance per bot, owning its own
database. Everything below it is importable for code that needs finer control.

```python
from payments_core import Payments, get_settings
```

## `Payments`

```python
class Payments:
    def __init__(self, settings: Settings | None = None) -> None: ...
```

`settings` defaults to `get_settings()`, which reads `PAYMENTS_*` from the
environment and `.env`.

### Lifecycle

| Method | Returns | Notes |
|---|---|---|
| `init()` | `Payments` | creates the schema, verifies the schema version, logs the bot/network/namespace. Idempotent. |
| `close()` | `None` | stops the watcher and disposes the engine |
| `start_watcher(*, poll_interval_seconds=None)` | `bool` | `True` if it started, `False` if already running |
| `stop_watcher(*, timeout=15.0)` | `None` | joins the thread |
| `is_watching` | `bool` | property |
| `poll_once(chain=None)` | `PollResult` | one synchronous pass; no thread |

`Payments` is a context manager:

```python
with Payments(get_settings()) as pay:
    pay.start_watcher()
    ...
```

### Invoices

```python
def create_invoice(
    self,
    *,
    user_id: str,
    chain: str,
    amount: str | int,
    reference: str | None = None,
    metadata: dict[str, Any] | None = None,
    ttl_seconds: int | None = None,
) -> InvoiceView
```

Creates an invoice and binds an address to it atomically. `bot_id` comes from
settings, so it is never passed here.

`amount` accepts a **string** or an `int`, never a `float` — a float round-trip on
an 18-decimal value silently loses atoms, and that is indistinguishable from an
underpayment. `amount="9.99"` is correct; `amount=9.99` raises `AmountError`.

| Method | Returns | Notes |
|---|---|---|
| `view(invoice_id)` | `InvoiceView \| None` | a renderable snapshot |
| `is_settled(invoice_id)` | `bool` | `paid` or `overpaid` |
| `cancel(invoice_id, *, actor="bot")` | `bool` | releases the address; `False` if not open |
| `open_invoices(chain=None)` | `list[InvoiceView]` | `pending` and `partial`, this network only |
| `audit(limit=50)` | `list[dict]` | recent audit rows, newest first |

### Address pool

```python
def seed_pool(self, chain: str, *, count: int = 10, start_index: int | None = None) -> list[str]
```

Pre-derives addresses. Required for Tron, where an address must be activated
(~1.1 TRX) before it can be used. `start_index` defaults to this bot's
`derivation_offset`.

### Escape hatch

```python
pay.session()   # a raw SQLAlchemy Session, for anything not wrapped here
```

## `InvoiceView`

A frozen dataclass, safe to hand to your presentation layer.

| Field | Type | Notes |
|---|---|---|
| `id` | `str` | UUID |
| `status` | `str` | see [statuses](watching.md#statuses) |
| `chain` | `str` | `tron`, `bsc`, `polygon`, `ethereum` |
| `network` | `str` | `mainnet` or `testnet` — recorded at creation |
| `asset` | `str` | `USDT` |
| `address` | `str` | where the payer sends |
| `expected_atoms` | `int` | integer atoms |
| `received_atoms` | `int` | seen, confirmed or not |
| `expected_human` | `str` | e.g. `"9.99"` |
| `received_human` | `str` | e.g. `"9.99"` |
| `expires_at` | `datetime` | timezone-aware, UTC |
| `is_open` | `bool` | still payable |
| `amount_uri` | `str` | wallet deep link |

Show `address` and `expected_human`. The `amount_uri` is best-effort; not every
wallet understands it.

## `PollResult`

```python
@dataclass(frozen=True)
class PollResult:
    chains: dict[str, dict[str, int]]   # per chain: invoices, transfers, settled

    @property
    def settled(self) -> int: ...
    @property
    def transfers(self) -> int: ...
```

## Keys

```python
from payments_core import (
    xpubs_from_mnemonic, xpub_from_mnemonic, seed_fingerprint, account_path, MnemonicError
)
```

| Function | Returns |
|---|---|
| `xpubs_from_mnemonic(mnemonic, *, account=0, passphrase="", chains=None)` | `dict[str, str]`, one per chain |
| `xpub_from_mnemonic(mnemonic, chain, *, account=0, passphrase="")` | `str` |
| `seed_fingerprint(mnemonic, *, passphrase="")` | 8-hex master fingerprint |
| `account_path(chain, account=0)` | e.g. `"m/44'/195'/0'"` |

Raises `MnemonicError` for an invalid phrase, `KeyError` for an unknown chain,
`ValueError` for a negative account.

There is no function that returns a private key. That is the point.

## Settings

```python
from payments_core import get_settings

settings = get_settings()                       # env + .env
settings = get_settings(db_url="sqlite:///./x.db", bot_id="shop")
```

`get_settings(**overrides)` accepts every field. See [Settings](settings.md) for
the full list.

Useful methods:

| Method | Returns |
|---|---|
| `spec_for(chain)` | the `ChainSpec` for this network, with contract overrides applied |
| `chains()` | the registry for the configured network |
| `enabled_chains()` | chains with an xpub configured |
| `rpc_for(chain)` / `tronscan_for(chain)` | resolved endpoint |
| `xpub_for(chain)` | configured xpub or `None` |
| `is_testnet()` | `bool` |
| `address_namespace()` | human description of the derivation range |
| `missing_contracts()` | enabled chains with no token contract |

## Lower-level modules

Import these when the facade is not enough. They take an explicit `Session`, so
you control the transaction.

```python
from payments_core.invoices import create_invoice, to_view, cancel_invoice, seed_pool
from payments_core.ledger import apply_transfers, recompute_invoice, rollback_orphans
from payments_core.watcher import Watcher
from payments_core.chains import build_adapter, ChainError
from payments_core.db import init_schema, make_engine, make_session_factory
```

## Errors

| Exception | Raised when |
|---|---|
| `payments_core.AmountError` | a float was passed, or more precision than the chain allows |
| `payments_core.MnemonicError` | an invalid BIP39 phrase |
| `payments_core.invoices.InvoiceError` | unknown chain, no contract, exhausted pool |
| `payments_core.chains.ChainError` | RPC/API failure — never an empty result |
| `payments_core.db.SchemaVersionError` | the database was created by an incompatible version |

`ChainError` is the one to catch around a watcher pass. It means "we do not know",
never "there were no payments".

## Type checking

The package ships `py.typed`, so annotations are visible to mypy and pyright
without a stub package.
