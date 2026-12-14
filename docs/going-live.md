# Going live

The checklist between "it works on a testnet" and "a stranger can pay me".

## 1. Configuration

```bash
PAYMENTS_NETWORK=mainnet
PAYMENTS_DB_URL=postgresql+psycopg://...   # or sqlite for a single host
PAYMENTS_BOT_ID=shop
PAYMENTS_EVM_XPUB_BSC=xpub6...
PAYMENTS_TRON_XPUB=xpub6...
```

- [ ] `PAYMENTS_BOT_ID` set to something meaningful — it is on every audit row.
- [ ] If any other bot shares this xpub, `PAYMENTS_DERIVATION_OFFSET` is disjoint.
      See [Multiple bots](multiple-bots.md).
- [ ] `.env` is `chmod 600` and owned by the service user, and is not in the
      container image.
- [ ] No seed phrase anywhere near the bot. Only xpubs.

## 2. Preflight

```bash
payments-core doctor
```

- [ ] `all checks passed`, exit code 0.
- [ ] `chain_id` matches the expected value for every EVM chain.
- [ ] `token decimals` matches the registry — 18 on BSC, 6 everywhere else.
- [ ] `namespace` is what you expect for this bot.

If `getLogs` fails here, it will fail in production and nothing will settle.
`doctor` names the endpoint; swap it and re-run.

## 3. Tron pool, if you take TRC20

```bash
payments-core seed-pool --chain tron --count 20
```

- [ ] Every printed address is **activated** — send it ~1.1 TRX. An unactivated
      Tron address cannot receive cleanly, and this is the most common avoidable
      support ticket.
- [ ] You have more addresses than your peak concurrent open invoices.

EVM chains need none of this: a fresh address costs nothing and needs no setup.

## 4. Thresholds

```bash
PAYMENTS_MIN_CREDIT_USDT=1        # dust floor
PAYMENTS_SWEEP_THRESHOLD_USDT=100 # don't pay gas to move $3
PAYMENTS_GAS_TANK_ALERT_TRON=20   # native coin, not USDT
PAYMENTS_GAS_TANK_ALERT_BSC=0.01
```

- [ ] The dust floor is above the smallest amount you would accept as payment.
- [ ] The sweep threshold is above the cost of the sweep, on each chain.
- [ ] The gas-tank alert is in the chain's **own coin** and is high enough to
      cover a few sweeps.

These are amounts, not atom counts — `1` means 1 USDT at 6 decimals and at 18.
See [Settings](settings.md#thresholds).

## 5. One real payment, by hand

- [ ] Send the smallest real payment you can: 1–2 USDT.
- [ ] Watch it go `pending` → `paid`.
- [ ] Reconcile it by hand on a block explorer: the address, the amount, the
      transaction hash, and the number of confirmations all match what the
      library reported.
- [ ] Check the audit log:

```bash
payments-core audit --limit 20
```

You should see `invoice.created` and `payment.confirmed` with the same tx id.

Then, deliberately:

- [ ] Send **less** than the invoice asks. It must stay `partial`, not `paid`.
- [ ] Let an invoice expire, then pay it. It must become `expired_paid`, not
      `paid`.

These two paths are what your customers will hit. Test them before they do.

## 6. Monitoring

The failure modes that matter are silent, so watch for them explicitly:

| What | Why |
|---|---|
| Watcher thread alive / process up | a dead watcher looks exactly like "nobody paid" |
| `detected` events older than the confirmation window | something is stuck; a chain may be unreachable |
| Invoices `pending` past their TTL with funds on chain | the classic silent loss |
| Gas tank below the alert level | sweeps will be skipped |
| Address pool near empty (Tron) | new invoices will start failing |

A crashed watcher logs an exception at ERROR level, and every pass that finds
transfers logs its counters. Alert on the absence of that line as well as on
errors.

## 7. Sweeping

`payments-core sweep --destination 0xYourColdWallet` is a **dry run** by default
and prints what it would move.

```bash
payments-core sweep --destination 0xYourColdWallet            # dry run
payments-core sweep --destination 0xYourColdWallet --execute  # real
```

!!! danger "The signer is not implemented"
    `sweeper._broadcast` raises on purpose. Moving funds requires an xprv, and
    this package deliberately does not ship signing code — wiring one into a host
    that runs a public bot puts spendable funds behind a webhook.

    Until you build that, funds accumulate on invoice addresses. That is safe
    (only your xpub's wallet can move them) but it is not swept. See the
    [operations guide](OPERATIONS.md#implementing-the-signer) for the intended
    split: a separate host, a separate key, ideally a hardware wallet.

## 8. Backups

- [ ] The database is backed up. It holds the only record of which address
      belongs to which invoice; losing it does not lose funds, but it loses the
      ability to attribute them.
- [ ] The seed is on paper, offline, and you have verified you can restore from
      it. A backup you have not restored from is a guess.

## What "done" looks like

A stranger pays, the bot grants access within a minute or two, the audit log has
the transaction hash, and you can reconcile the amount on a block explorer
without asking anyone anything.
