# Command line

The package installs a `payments-core` command for operators. Every command reads
the same `PAYMENTS_*` environment (and `.env`) as the library.

```bash
payments-core --help
```

```text
usage: payments-core [-h]
                     {init-db,seed-pool,create-invoice,show,cancel,audit,watch,doctor,keys,sweep} ...
```

## `keys`

Derive account xpubs from a seed phrase. Reads the phrase from **stdin**, never
argv, so it cannot land in shell history or `ps` output. Writes nothing to disk.

```bash
payments-core keys
payments-core keys --account 1
```

See [Seed → xpubs](seed-to-xpub.md).

## `doctor`

Preflight a configuration. Run this after any change to a network, endpoint or
contract.

```bash
payments-core doctor
```

```text
bot       shop
network   MAINNET
db        sqlite:///./shop-bot.db
namespace indices 0+ on this xpub (the default namespace)
          WARNING: default namespace. If another bot shares this xpub, ...

[bsc] BNB Smart Chain (BEP20)
  contract      0x55d398326f99059fF775485246999027B3197955
  decimals      18  confirmations 25
  endpoint      https://bsc-rpc.publicnode.com
  head          139264535
  chain_id      56 (expected 56) OK
  token decimals 18 (expected 18) OK
  getLogs       OK at width 1000 (0 rows)

all checks passed
```

What it verifies, per enabled chain:

| Check | Catches |
|---|---|
| resolved contract, endpoint, head | misconfiguration |
| `eth_chainId` vs the registry | a testnet build pointed at a mainnet endpoint |
| `decimals()` off the real contract | the 18-decimal BSC trap |
| one real `eth_getLogs` at the chain's width | an endpoint that resolves but cannot scan |
| namespace | two bots sharing one address range |

Exits non-zero if anything fails.

## `init-db`

Create missing tables and verify the schema version.

```bash
payments-core init-db
```

```text
schema ready at sqlite:///./shop-bot.db
```

## `seed-pool`

Pre-derive addresses. Required for Tron; harmless on EVM.

```bash
payments-core seed-pool --chain tron --count 20
payments-core seed-pool --chain bsc --count 5 --start-index 1000
```

```text
TUEZSdKsoDHQMeZwihtdoBiN46zxhGWYdH
TVF2Mp9QY7FEGTnr3DBpFLobA6jguHyMvi
...
created 20 leases on tron
```

`--start-index` defaults to the bot's `derivation_offset`.

**Then activate the Tron addresses** by sending each ~1.1 TRX. An unactivated
address cannot receive cleanly. See [Tron addresses](chains.md#tron-addresses-need-activation).

## `create-invoice`

Create an invoice from the shell. For testing and manual operations — a bot
creates its own.

```bash
payments-core create-invoice --chain bsc --amount 12.50
payments-core create-invoice --chain tron --amount 5 --user user-42
```

## `show`

Inspect an invoice and its events.

```bash
payments-core show <invoice-id>
```

```text
chain       bsc on mainnet (USDT)
address     0x9858EfFD232B4033E47d90003D41EC34EcaEda94
expected    12.5
  received  12.5
  credited  12.5
status      paid
expires     2026-12-14T18:30:00+00:00
events
  confirmed        12.5  0xabc123…  conf=31
```

## `cancel`

Cancel an open invoice and release its address.

```bash
payments-core cancel <invoice-id>
```

## `audit`

Tail the append-only audit log, newest first.

```bash
payments-core audit --limit 50
```

```text
2026-12-14T12:00:01+00:00  bot       invoice.created          1f3c…  {"chain": "bsc", ...}
2026-12-14T12:01:14+00:00  system    payment.confirmed        1f3c…  {"tx_id": "0xabc…"}
```

Nothing in the package updates or deletes these rows.

## `watch`

The long-running watcher, as its own process.

```bash
payments-core watch
payments-core watch --iterations 1     # one pass, then exit
```

```text
2026-12-14 12:00:00 INFO payments_core.watcher: watcher starting: bot=shop network=MAINNET chains=['bsc'] interval=15s namespace=indices 0+ ...
```

Run one watcher per database.

## `sweep`

Consolidate settled addresses to your cold wallet. **Dry run by default.**

```bash
payments-core sweep --destination 0xYourColdWallet              # dry run
payments-core sweep --destination 0xYourColdWallet --execute    # real
payments-core sweep --destination 0xYourColdWallet --chain bsc
```

```text
chain   address                                       amount     state
bsc     0x9858EfFD232B4033E47d90003D41EC34EcaEda94     150.00     would_sweep
```

!!! danger "`--execute` raises"
    `sweeper._broadcast` is not implemented on purpose. Moving funds needs an
    xprv, and this package does not ship signing code. The destination is a
    required argument and is never read from the database, a webhook or user
    input — a sweeper that can be told where to send funds is a wallet-drain
    waiting to happen.

    See [Implementing the signer](OPERATIONS.md#implementing-the-signer).
