# payments-core

[![PyPI](https://img.shields.io/pypi/v/payments-core)](https://pypi.org/project/payments-core/)
[![Python](https://img.shields.io/pypi/pyversions/payments-core)](https://pypi.org/project/payments-core/)
[![CI](https://github.com/hesamimany/payments-core/actions/workflows/ci.yml/badge.svg)](https://github.com/hesamimany/payments-core/actions/workflows/ci.yml)
[![Docs](https://img.shields.io/badge/docs-hesamimany.github.io%2Fpayments--core-blue)](https://hesamimany.github.io/payments-core/)
[![License: MIT](https://img.shields.io/pypi/l/payments-core)](LICENSE)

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

pay.start_watcher()
view = pay.create_invoice(user_id="42", chain="bsc", amount="9.99")
print(view.address, view.expected_human, view.status)
```

```text
0x9858EfFD232B4033E47d90003D41EC34EcaEda94 9.99 USDT pending
```

That is the whole integration.

## Documentation

**Full documentation: <https://hesamimany.github.io/payments-core/>**

| I want to… | Read |
|---|---|
| Install it and take a first payment | [Quickstart](https://hesamimany.github.io/payments-core/quickstart/) |
| Turn my seed into xpubs | [Seed → xpubs](https://hesamimany.github.io/payments-core/seed-to-xpub/) |
| Know every method and field | [Python API](https://hesamimany.github.io/payments-core/api/) |
| Tune thresholds, endpoints, intervals | [Settings](https://hesamimany.github.io/payments-core/settings/) |
| Understand decimals, contracts, Tron activation | [Chains](https://hesamimany.github.io/payments-core/chains/) |
| Run several bots on one wallet | [Multiple bots](https://hesamimany.github.io/payments-core/multiple-bots/) |
| Test without real money | [Testing on a testnet](https://hesamimany.github.io/payments-core/testnet/) |
| Go to production | [Going live](https://hesamimany.github.io/payments-core/going-live/) |
| Run it as an operator | [Operations guide](https://hesamimany.github.io/payments-core/OPERATIONS/) |
| Know what it defends against | [Threat model](https://hesamimany.github.io/payments-core/THREAT-MODEL/) · [Security policy](https://hesamimany.github.io/payments-core/security/) |

The site source lives in [`docs/`](docs) and is built with MkDocs Material
(`pip install -e ".[docs]" && mkdocs serve`).

## Install

```bash
pip install payments-core          # or: uv pip install payments-core
```

Python 3.11+. Five runtime dependencies — `sqlalchemy`, `httpx`, `pydantic`,
`pydantic-settings`, `bip-utils`. No web3, no eth-account, no Solidity toolchain:
the package never signs. PostgreSQL via `pip install "payments-core[postgres]"`.

## Three steps

**1. Seed → xpubs, once, offline.** The library is watch-only; it needs an xpub.

```bash
payments-core keys        # paste the phrase on stdin, prints xpubs + fingerprint
```

All EVM chains share one derivation path, so one xpub serves BSC, Polygon and
Ethereum. Never put the seed in the bot's config — the library refuses a seed
phrase pasted into an `*_XPUB` setting, because that is a drained wallet, not a
typo.

**2. Point it at a database.** One per bot. `init()` creates the tables.

```python
pay = Payments(get_settings(
    db_url="sqlite:///./shop-bot.db",
    evm_xpub_bsc="xpub6DCoCpSuQZB2...",
)).init()
```

Every setting is also an environment variable (`PAYMENTS_DB_URL`, …) — see
[`.env.example`](.env.example).

**3. Create invoices and watch.** `pay.start_watcher()` runs a daemon thread;
`payments-core watch` runs it as its own process instead.

```bash
payments-core doctor     # preflight: chain ids, decimals, one real scan
```

## Supported chains

| Chain | Asset | Decimals | Confirmations | Address strategy |
|---|---|---|---|---|
| Tron | USDT TRC20 | 6 | 19 (~1 min) | pre-activated pool |
| BNB Smart Chain | USDT BEP20 | **18** | 25 | fresh per invoice |
| Polygon | USDT | 6 | 64 | fresh per invoice |
| Ethereum | USDT ERC20 | 6 | 12 | fresh per invoice |

`PAYMENTS_NETWORK=testnet` swaps the whole registry for test chains. Decimals and
confirmation counts are identical across networks on purpose, so the testnet path
exercises the same arithmetic.

> **BEP20 USDT is 18 decimals**, every other USDT is 6. Getting it wrong misprices
> every BSC invoice by twelve orders of magnitude, so `doctor` reads `decimals()`
> off the deployed contract and compares it to the registry.

## Guarantees, and how they are enforced

Each row is a test, not an intention. The full table with the test name for each
row is in [Testing → Guarantees](https://hesamimany.github.io/payments-core/testing/#guarantees-and-the-test-that-enforces-each).

| Guarantee | Mechanism |
|---|---|
| A payment is credited at most once | `UNIQUE (network, chain, tx_id, log_index)` + `ON CONFLICT DO NOTHING` |
| No credit before confirmation | events below the chain's threshold stay `detected` |
| A payment seen early still settles | its confirmations are refreshed and it is promoted |
| A reorged payment is un-credited | block-hash re-verification, credit recomputed |
| Two invoices never share an address | row-locked lease allocation |
| Atom precision is exact past 2⁶³ | `AtomAmount` stores canonical decimal strings |
| An RPC outage is not "no payments" | adapters raise; the loop retries, never guesses |
| The default endpoint can actually scan | a live test runs a real `eth_getLogs` per chain |
| A network switch cannot re-point an invoice | the invoice records its network |
| Dust cannot settle an invoice | a floor expressed in USDT, capped by the invoice |
| A look-alike token is not money | the contract address is compared, never the symbol |
| Bots cannot spend | only xpubs are loaded; no signing code exists |

## What is deliberately not here

- **No hot-key signing.** `sweeper._broadcast` raises by design. Wiring an xprv
  into a host that runs a public bot puts spendable funds behind a webhook — see
  the [operations guide](https://hesamimany.github.io/payments-core/OPERATIONS/).
- **No HTTP gateway.** It is an importable package.
- **No custody, no multi-tenant onboarding, no KYC.** Different product, different
  risk profile.

## Development

```bash
git clone https://github.com/hesamimany/payments-core
cd payments-core
uv venv && uv pip install -e ".[dev,docs]"

.venv/bin/python -m pytest tests/ -q        # 157 offline tests
.venv/bin/ruff check src tests examples
.venv/bin/mkdocs serve                      # docs at :8000
```

Two more suites need external services, and both are skipped by default:

```bash
# against a local anvil devnet with a throwaway ERC20
./tests/devnet/up.sh
PAYMENTS_DEVNET_RPC=http://127.0.0.1:8545 .venv/bin/python -m pytest tests/test_devnet.py -q

# read-only probes of the public testnets, plus one real Nile settlement
PAYMENTS_LIVE=1 .venv/bin/python -m pytest tests/test_live.py -q
```

See [Testing](https://hesamimany.github.io/payments-core/testing/) for what each
rung catches.

## License

MIT — see [LICENSE](LICENSE).
