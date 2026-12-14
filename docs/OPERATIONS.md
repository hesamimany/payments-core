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

## Why Tron uses a pool and EVM does not

Creating an EVM address is free — it is just a number. Creating a *usable* Tron
address costs ~1.1 TRX (account creation, paid by the first funder), and USDT
sent to an unactivated address leaves the payer unable to be credited cleanly.

So: EVM derives a fresh address per invoice (perfect privacy, zero cost); Tron
leases from a pre-activated pool. A pooled address returns to `FREE` only after
the sweeper has emptied it — never while it still holds a payer's money.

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
* Only balances at or above `sweep_threshold_atoms` (default 100 USDT) move.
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

`PAYMENTS_GAS_TANK_ALERT_ATOMS` is the floor below which the sweeper refuses to
act. Set an alert on the log line, or a cron that checks
`payments-core sweep` output.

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
