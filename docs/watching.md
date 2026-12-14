# Watching for payments

The watcher is the only component that reads chain state. It never signs
anything and never sees a private key.

## Running it

=== "In your bot (simplest)"

    ```python
    pay = Payments(get_settings()).init()
    pay.start_watcher()          # daemon thread, idempotent
    ...
    pay.stop_watcher()           # on shutdown
    pay.close()
    ```

    `start_watcher()` returns `True` if it started the loop and `False` if one was
    already running, so calling it twice is harmless. The thread is a daemon, so a
    bot that forgets to stop it still exits cleanly.

    `poll_interval_seconds` can be passed per call:

    ```python
    pay.start_watcher(poll_interval_seconds=5)
    ```

=== "As its own process"

    ```bash
    payments-core watch
    ```

    Better isolation, and the watcher can keep running while you deploy the bot.
    It reads the same `.env`, so point it at the same `PAYMENTS_DB_URL`.

    Only one watcher per database. Two threads polling the same SQLite file
    duplicate work and race on the block cursor.

=== "On your own schedule"

    ```python
    result = pay.poll_once()          # every enabled chain
    result = pay.poll_once("bsc")     # one chain
    result.settled, result.transfers  # counters
    ```

    Useful for a cron job or a bot that already has a scheduler. Each call is one
    pass, synchronous.

## What a pass does

1. Read the chain head.
2. Scan `(cursor, head]` for `Transfer` logs to **your open invoice addresses
   only** — the result set is proportional to your invoices, not to global USDT
   traffic.
3. Record any new transfer as an event in state `detected`.
4. Refresh the confirmation count of events already recorded, and promote them to
   `confirmed` once they cross the chain's threshold.
5. Recompute each affected invoice's status from its confirmed events.
6. Advance the cursor.

A pass that finds nothing still advances the cursor, so a restart does not rescan
history. The very first pass looks back one confirmation window, no further.

## Statuses

`pay.view(id).status` is one of:

| Status | Meaning | What your bot should do |
|---|---|---|
| `pending` | created, nothing confirmed yet | show the address, keep polling |
| `partial` | something confirmed, but under the tolerance | wait, or ask for the remainder |
| `paid` | confirmed within tolerance | **grant access** |
| `overpaid` | confirmed, above tolerance | grant access, flag for a human |
| `expired` | TTL passed with no payment | stop showing it |
| `expired_paid` | paid after expiry | **needs a human** — do not auto-grant |
| `cancelled` | cancelled by the bot or operator | ignore |
| `refunded` | marked refunded | ignore |

`pay.is_settled(id)` is a shortcut for `paid` or `overpaid`.

!!! warning "`expired_paid` is not `paid`"
    A payment that lands after the invoice expired is never silently accepted —
    auto-crediting a late payment is how "I paid but got nothing" becomes a
    support fight. Surface it and decide.

## Events

Behind each invoice are `payment_event` rows, in one of three states:

| State | Meaning |
|---|---|
| `detected` | seen on chain, below the confirmation threshold, credits nothing |
| `confirmed` | past the threshold, counted |
| `orphaned` | its block was reorged away, no longer counted |

A payment the watcher sees *early* is normal, not an edge case: it polls every
15 seconds while BSC needs 25 blocks (~75s) and Tron 19 (~57s). The event is
refreshed on each pass and promoted when it crosses the threshold.

## Exactly-once crediting

Idempotency is enforced by the database, not by the watcher's memory:

```sql
UNIQUE (network, chain, tx_id, log_index)   -- on payment_event
```

Restart the watcher, replay a block range, or run two replicas — the second
insert is refused by the constraint and the invoice is recomputed from the events
that survive. A test asserts this on both SQLite and PostgreSQL.

The `log_index` in that key matters: one transaction can carry several transfers
(a batch payment for two invoices), and they are distinct payments.

## Confirmation thresholds

| Chain | Confirmations | Roughly |
|---|---|---|
| Tron | 19 | ~1 minute |
| BNB Smart Chain | 25 | ~75 seconds |
| Polygon | 64 | ~2 minutes |
| Ethereum | 12 | ~2.5 minutes |

Lower them and you credit a payment that can still be reorged away; raise them
and users wait. The defaults are the exchange norm. They live in the chain
registry, per network, and are the same on testnet so the test path exercises the
real timing.

## Reorgs

If a confirmed payment's block hash no longer matches the canonical chain, the
event is marked `orphaned` and the invoice's credit is recomputed — which can
move it from `paid` back to `pending`.

This is checked on EVM chains every pass, up to `reorg_check_depth` blocks back.
**Tron has no reorg check**: a Tron receipt carries no canonical block hash, so
settlement relies on the 19-block window instead. That is a documented tradeoff,
not an oversight.

## Expiry

Each pass also expires invoices whose TTL has passed with no payment, releasing
the address back to the pool. An invoice that received *anything* is left alone
until the grace period (`PAYMENTS_GRACE_SECONDS`, default 1 hour) elapses, so a
late payer does not lose an address that is still being paid.

## If a chain is down

An RPC error is logged and the loop moves to the next chain. It is never
interpreted as "no payments arrived" — that is the failure mode this package
exists to avoid. The pass for that chain raises, the loop retries next interval,
and the cursor does not advance past the failure.

A crashed watcher thread logs an exception at ERROR level. Silence there would be
indistinguishable from "nobody has paid yet", so it is deliberately loud.

## Tuning the interval

`PAYMENTS_POLL_INTERVAL_SECONDS` (default 15). Lower means faster detection and
more RPC calls; higher means fewer calls and a longer gap between a payment
landing and your bot noticing.

The confirmation threshold — not the poll interval — decides when money is
credited, so a shorter interval only makes the *status* change sooner. It never
credits earlier.

## Next

- [Multiple bots](multiple-bots.md) — one database each, and the address-namespace rule.
- [Going live](going-live.md) — the pre-launch checklist.
