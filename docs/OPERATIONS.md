# Operations

## Process topology

Three processes, three privilege levels. Keep them on separate users at minimum.

| Process | Needs | Holds | Can lose |
|---|---|---|---|
| bot A / bot B | xpub, DB write | nothing secret | nothing (funds) |
| `payments-core watch` | xpub, chain RPC, DB write | nothing secret | nothing (funds) |
| sweeper | **xprv**, chain RPC, DB write | spendable keys | everything |

The bots and the watcher can only *observe*. Only the sweeper can move funds, and
it moves them to one allowlisted destination.

## First-time setup

```bash
# 1. Generate the wallet. Do this offline or on the sweeper host.
#    Any BIP39/BIP32 tool works; you need the account-level xpubs:
#      EVM  m/44'/60'/0'    -> PAYMENTS_EVM_XPUB_*
#      Tron m/44'/195'/0'   -> PAYMENTS_TRON_XPUB
#    Write the seed on paper. Do not photograph it.

# 2. Configure the watch-only hosts with xpubs ONLY.
cp .env.example .env
$EDITOR .env        # xpubs, RPC URLs, DB URL

# 3. Create the schema.
payments-core init-db

# 4. Tron only: pre-activate the address pool.
payments-core seed-pool --chain tron --start-index 0 --count 10
#    Then send ~1.1 TRX to each printed address from the sweeper wallet.
#    USDT transfers to an unactivated Tron address are the #1 avoidable support
#    ticket. Activation costs the sender ~1.1 TRX; you pay it once, up front.

# 5. Start the watcher.
payments-core watch
```

## Running several bots

Each bot is its own process, its own database, its own ``Payments`` instance:

```python
from payments_core import Payments, get_settings

pay = Payments(get_settings()).init()   # bot_id, db, network, namespace
pay.start_watcher()                     # daemon thread, idempotent
```

| Per bot | Why it is per bot |
|---|---|
| `PAYMENTS_DB_URL` | its own SQLite/Postgres database; no shared write path |
| `PAYMENTS_BOT_ID` | stamped on every invoice, so an audit row says whose it is |
| `PAYMENTS_DERIVATION_OFFSET` | partitions the address space — see below |
| `PAYMENTS_TRON_XPUB` / `PAYMENTS_EVM_XPUB_*` | may be shared, if the offsets are disjoint |

### The address-namespace rule

This is the one thing that is *not* isolated by giving each bot its own database,
and it fails silently and expensively.

Every bot's lease table starts empty, so every bot derives index 0. Two bots on
one xpub therefore hand out **the same address**, both watchers scan it, and a
single transfer settles an invoice in *both* databases — two customers, one
payment, two grants of access, no error anywhere.

```bash
# bot 1
PAYMENTS_BOT_ID=shop     PAYMENTS_DERIVATION_OFFSET=0
# bot 2
PAYMENTS_BOT_ID=games    PAYMENTS_DERIVATION_OFFSET=100000
# bot 3
PAYMENTS_BOT_ID=support  PAYMENTS_DERIVATION_OFFSET=200000
```

Give each bot a block big enough for its lifetime: 100 000 indices is 100 000
invoices on that chain, and EVM indices are free (a fresh address costs nothing).
For Tron the pool is what costs money, so size the block to the pool you will
actually pre-activate.

The stronger alternative is one account-level xpub per bot
(`m/44'/60'/1'`, `/2'`, …): that partitions the space one level up, and a bot that
is given the wrong offset still cannot collide with a bot on a different account.

`payments-core doctor` prints the namespace it is running with and warns when it
is the default. The watcher logs it on every start. Nothing can inspect the other
bots' databases, so this is a configuration rule — stated loudly rather than
assumed.

## mainnet vs testnet

`PAYMENTS_NETWORK` selects a whole registry, not just endpoints:

| | mainnet | testnet |
|---|---|---|
| Tron | `TR7NHqjeK…` @ `api.trongrid.io` | `TXYZopYRdj…` (Nile) @ `nile.trongrid.io` |
| BSC | `0x55d39832…` (18 dec), chain 56 | `0x337610d2…` (18 dec), chain 97 |
| Polygon | `0xc2132D05…`, chain 137 | no canonical token — supply one, chain 80002 |
| Ethereum | `0xdAC17F95…`, chain 1 | no canonical token — supply one, chain 11111111 |

Decimals and confirmation counts are identical on both networks on purpose: the
testnet rung has to exercise the same arithmetic and the same confirmation path,
or it hides the bug it exists to catch.

A testnet with no canonical USDT (Sepolia, Amoy) must be given a contract —
deploy a throwaway ERC20 with `decimals() == 6` and an open mint, then set
`PAYMENTS_CONTRACT_POLYGON` / `PAYMENTS_CONTRACT_ETHEREUM`. Starting with the
chain enabled and no contract is refused, because an empty contract matches no
transfer: the watcher would scan forever and settle nothing, silently.

**Every money-bearing row records its network.** Invoices, payment events, leases,
cursors and sweep records carry `network`. That is what stops a config change
from re-pointing a live mainnet invoice at a worthless test token, and it keeps a
mainnet cursor (~139M blocks) from being reused as a testnet one.

Before pointing anything at a network, run the preflight:

```bash
payments-core doctor
```

It prints the resolved contract, endpoint and head per enabled chain, verifies
the endpoint's `chain_id` against the registry, reads `decimals()` off the real
contract, and runs one real `eth_getLogs` at the chain's own width. It exits
non-zero on any mismatch — including the expensive one, a testnet build pointed
at a mainnet endpoint (`chain_id 56, expected 97`).

## Choosing an RPC endpoint

An endpoint being reachable says nothing about whether it can serve the query
the watcher makes. Two well-known defaults could not:

| Endpoint | `eth_getLogs` answer |
|---|---|
| `bsc-dataseed.binance.org` | `-32005 limit exceeded` at every width, down to 10 blocks |
| `polygon-rpc.com` | `403 tenant disabled` (tenant deleted, URL still resolves) |

Neither fails at startup, so the symptom is an invoice that never settles while
the process looks healthy. The shipped defaults
(`bsc-rpc.publicnode.com`, `polygon-bor-rpc.publicnode.com`) were chosen by
running the adapter's own query against them.

Before changing an endpoint, and after any provider announces a change:

```bash
PAYMENTS_LIVE=1 .venv/bin/python -m pytest tests/test_live.py -q
```

That suite runs one real watcher pass per enabled EVM chain against whatever
`PAYMENTS_RPC_*` points at. It is the only check that distinguishes "the URL
resolves" from "the endpoint can settle an invoice".

Range width is per chain (`ChainSpec.max_block_range`) and the adapter narrows
automatically when a node refuses a range, honouring a retry hint if the node
gives one. If it has to shrink to the 10-block floor, it raises instead of
retrying forever — a watcher that cannot scan must not look idle.

### Tronscan rate limits

The Tron discovery feed is `apilist.tronscanapi.com` (mainnet) /
`nileapi.tronscan.org` (Nile). Anonymous callers get 3 requests/second and are
**suspended** on breach — observed HTTP 429 with suspensions of 5 to 120 seconds.
The adapter makes one feed request per address per page, so a pool of addresses
trips this quickly.

- Set `PAYMENTS_TRONSCAN_API_KEY` for anything beyond a handful of addresses.
- A 429 is retried a bounded number of times (honouring `Retry-After`, capped at
  5s); if it still fails the pass raises and the loop retries next cycle.
- `payments-core doctor` deliberately makes a real feed request, so running it in
  a tight loop is itself enough to trigger a suspension.

## Why Tron uses a pool and EVM does not

Creating an EVM address is free — it is just a number. Creating a *usable* Tron
address costs ~1.1 TRX (account creation, paid by the first funder), and USDT
sent to an unactivated address leaves the payer unable to be credited cleanly.

So: EVM derives a fresh address per invoice (perfect privacy, zero cost); Tron
leases from a pre-activated pool. A pooled address returns to `FREE` only after
the sweeper has emptied it — never while it still holds a payer's money.

## Schema changes

There is no migration tool: `init_schema` runs `CREATE TABLE IF NOT EXISTS`, so it
creates missing tables and **never alters an existing one**. Adding a column to a
live database is a manual, reviewed step.

The network columns are such a change. On a database created before they existed,
apply the equivalent of:

```sql
ALTER TABLE invoice       ADD COLUMN network VARCHAR(16) NOT NULL DEFAULT 'mainnet';
ALTER TABLE payment_event ADD COLUMN network VARCHAR(16) NOT NULL DEFAULT 'mainnet';
ALTER TABLE address_lease ADD COLUMN network VARCHAR(16) NOT NULL DEFAULT 'mainnet';
ALTER TABLE sweep_record  ADD COLUMN network VARCHAR(16) NOT NULL DEFAULT 'mainnet';

ALTER TABLE chain_cursor  ADD COLUMN network VARCHAR(16) NOT NULL DEFAULT 'mainnet';
ALTER TABLE chain_cursor  DROP CONSTRAINT chain_cursor_pkey,
                          ADD PRIMARY KEY (network, chain);

ALTER TABLE payment_event DROP CONSTRAINT uq_payment_event_chain_tx,
                          ADD CONSTRAINT uq_payment_event_chain_tx
                          UNIQUE (network, chain, tx_id, log_index);

ALTER TABLE address_lease DROP CONSTRAINT uq_lease_chain_index,
                          ADD CONSTRAINT uq_lease_chain_index
                          UNIQUE (network, chain, derivation_index);
```

Existing rows default to `mainnet`, which is correct for anything created before
the split. Verify with `payments-core doctor` and one watcher pass before trusting
it: a wrong constraint on `payment_event` is the one that breaks idempotency.

## The sweep

Receiving costs you nothing (the payer pays gas). Moving funds costs you gas.

```bash
# Always dry-run first. It prints what it would do and touches nothing.
payments-core sweep --destination 0xYourColdWallet

# Then, once the numbers look right:
payments-core sweep --destination 0xYourColdWallet --execute
```

Rules the sweeper enforces:

* Only addresses bound to a **settled** invoice are considered.
* Only balances at or above `PAYMENTS_SWEEP_THRESHOLD_USDT` (default 100) move.
  Below that, funds stay put — paying $1.80 of TRX to move $3 is a loss.
* The gas tank is checked first. A low tank logs an error and skips rather than
  burning the sweep amount on fees.
* Every attempt lands in `sweep_record`, failures included.

### Implementing the signer

`payments_core.sweeper._broadcast` raises on purpose. Implement it in a private
module on the sweeper host:

```python
# sweeper_private/sign.py   — NOT in this repo, NOT on the bot host
def broadcast(adapter, settings, candidate, destination):
    xprv = settings.xprv_for(candidate.chain)          # from a secrets manager
    # derive the private key at candidate.index, build a transfer to
    # destination, sign, send raw transaction, return the txid
    ...
```

Use a hardware wallet or an HSM if the volume ever justifies it. The point of
the split is that a compromised bot host yields zero spendable material.

## Gas tank

Each invoice address needs a little native token to send its USDT out:
TRX on Tron, BNB/POL/ETH on the EVM chains.

* Tron: ~6.4 TRX per transfer to an address that already holds USDT, ~13 TRX to
  an empty one. Renting energy cuts this to ~1 TRX per transfer.
* BSC: fractions of a cent per transfer.
* Ethereum: often more than a small invoice is worth — this is why Ethereum is
  disabled by default for low-ticket sales.

`PAYMENTS_GAS_TANK_ALERT_<CHAIN>` is the floor below which the sweeper refuses
to act, expressed in that chain's **own native coin**:

| Chain | Default | Rationale |
|---|---|---|
| `TRON` | 20 TRX | ~6.4 TRX per sweep to a funded address; 20 covers a few |
| `BSC` | 0.01 BNB | a sweep costs a fraction of a cent |
| `POLYGON` | 1 POL | |
| `ETHEREUM` | 0.01 ETH | |

Set an alert on the log line, or a cron that checks
`payments-core sweep` output.

### Thresholds are amounts, never atoms

`PAYMENTS_MIN_CREDIT_USDT` and `PAYMENTS_SWEEP_THRESHOLD_USDT` are whole USDT and
are converted per chain through that chain's decimals. This is not cosmetic:

| Setting | Old atom value | Tron (6 dec) | BSC (18 dec) |
|---|---|---|---|
| dust floor | `1_000_000` | 1 USDT ✅ | **1e-12 USDT** — a 1-atom transfer cleared it |
| sweep threshold | `100_000_000` | 100 USDT ✅ | **1e-10 USDT** — every address qualified |
| gas alert | `5e16` | **50 billion TRX** — every Tron sweep skipped forever | 0.05 BNB ✅ |

The old `*_ATOMS` variables are now **rejected at startup** with a pointer to the
replacement, rather than silently ignored (which would have quietly applied a
default instead).

## Daily checks

```bash
payments-core audit --limit 100     # any unexpected status transitions?
payments-core sweep --destination <cold>   # dry run; are balances accumulating?
```

Reconcile monthly: sum `credited_atoms` per chain and compare against the sum of
balances you can see in a block explorer for your derived addresses. A mismatch
means either a watcher bug or an unswept address — both worth knowing about.

## Backups

* **SQLite:** copy the file while the watcher is stopped, or use `VACUUM INTO`
  while it runs. WAL mode means a naive `cp` of just the `.db` file can miss
  recent commits — take `.db`, `.db-wal`, and `.db-shm` together.
* **PostgreSQL:** normal `pg_dump` / point-in-time recovery.

The database is *derivable* in principle (the chain is the source of truth), but
`payment_event` rows are what stop double-crediting. Losing them means a rescan
could re-credit. Back them up.

## Upgrades and migrations

The schema is created by `init_schema` (SQLAlchemy `create_all`). It creates
missing tables; it does not alter existing ones. Before changing a column:

1. Take a backup.
2. Write the migration by hand (or add Alembic — the models are declarative, so
   `alembic revision --autogenerate` works out of the box).
3. Test it against a copy of production data, not an empty database.

## Incident: a payment was credited twice

1. Stop the watcher: `systemctl stop payments-watcher`.
2. `payments-core show <invoice-id>` — look at `payment_event` rows.
3. The duplicate is a row that should not exist given `UNIQUE (chain, tx_id,
   log_index)`. If it does exist, the constraint is missing — check the schema
   actually has `uq_payment_event_chain_tx`.
4. Reverse the extra credit by hand in the bot's own entitlement store. Do not
   delete audit rows; add a correcting entry.

## Incident: funds at an address you cannot sweep

1. `payments-core show <invoice-id>` to confirm the derivation index.
2. Re-derive the address from the xpub at that index — if it matches, the key
   exists and the problem is gas or RPC.
3. Check native balance: `adapter.native_balance(address)`.
4. If the address was never activated (Tron), activate it — the funds are there,
   they are just immovable until the account exists.
