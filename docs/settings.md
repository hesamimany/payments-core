# Settings

Every setting is a field on `Settings` and an environment variable prefixed
`PAYMENTS_`, read from the environment and from `.env`.

```python
pay = Payments(get_settings(db_url="sqlite:///./bot.db", bot_id="shop")).init()
```

```bash
PAYMENTS_DB_URL=sqlite:///./bot.db
PAYMENTS_BOT_ID=shop
```

## Identity and network

| Setting | Env var | Default | Meaning |
|---|---|---|---|
| `bot_id` | `PAYMENTS_BOT_ID` | `default` | stamped on every invoice this bot creates |
| `network` | `PAYMENTS_NETWORK` | `mainnet` | `mainnet` or `testnet`; selects the whole registry |
| `derivation_offset` | `PAYMENTS_DERIVATION_OFFSET` | `0` | first index this bot owns — see [Multiple bots](multiple-bots.md) |
| `log_level` | `PAYMENTS_LOG_LEVEL` | `INFO` | standard logging level |

## Database

| Setting | Env var | Default |
|---|---|---|
| `db_url` | `PAYMENTS_DB_URL` | `sqlite:///./payments.db` |

SQLite runs in WAL mode with `BEGIN IMMEDIATE` and a 30s busy timeout. PostgreSQL
needs `payments-core[postgres]`.

## Keys

Watch-only public keys at the account level. **Never a seed phrase** — pasting one
is refused at startup.

| Setting | Env var |
|---|---|
| `evm_xpub_bsc` | `PAYMENTS_EVM_XPUB_BSC` |
| `evm_xpub_polygon` | `PAYMENTS_EVM_XPUB_POLYGON` |
| `evm_xpub_ethereum` | `PAYMENTS_EVM_XPUB_ETHEREUM` |
| `tron_xpub` | `PAYMENTS_TRON_XPUB` |

A chain is enabled by having an xpub. Nothing else turns it on.

`evm_xprv_*` and `tron_xprv` exist for the sweeper host only. The library never
uses them, because it never signs.

## Endpoints

Unset means "use the default for the configured network".

| Setting | Env var | Mainnet default |
|---|---|---|
| `rpc_bsc` | `PAYMENTS_RPC_BSC` | `https://bsc-rpc.publicnode.com` |
| `rpc_polygon` | `PAYMENTS_RPC_POLYGON` | `https://polygon-bor-rpc.publicnode.com` |
| `rpc_ethereum` | `PAYMENTS_RPC_ETHEREUM` | `https://ethereum-rpc.publicnode.com` |
| `trongrid` | `PAYMENTS_TRONGRID` | `https://api.trongrid.io` |
| `tronscan` | `PAYMENTS_TRONSCAN` | `https://apilist.tronscanapi.com` |

Testnet defaults are the testnet equivalents (`nile.trongrid.io`,
`nileapi.tronscan.org`, `*-testnet-rpc.publicnode.com`).

| Setting | Env var | Meaning |
|---|---|---|
| `trongrid_api_key` | `PAYMENTS_TRONGRID_API_KEY` | raises the TronGrid rate limit |
| `tronscan_api_key` | `PAYMENTS_TRONSCAN_API_KEY` | raises the Tronscan rate limit (3 rps anonymous) |
| `evm_max_block_range` | `PAYMENTS_EVM_MAX_BLOCK_RANGE` | override the per-chain `eth_getLogs` width |

!!! warning "Choose endpoints by probing, not by reputation"
    Two well-known endpoints could not serve the one call that matters:
    `bsc-dataseed.binance.org` answers `-32005 limit exceeded` for every range,
    and `polygon-rpc.com` answers `403 tenant disabled`. Both resolve, both answer
    `eth_blockNumber`, and neither can settle an invoice.

    Run `payments-core doctor` after changing an endpoint. It performs a real
    scan and fails loudly.

The adapter narrows a refused range automatically (honouring the node's own retry
hint) down to a 10-block floor, then raises rather than retrying forever.

## Token contracts

Leave unset on mainnet and on Tron Nile / BSC testnet — the registry has the
canonical contract. Sepolia and Amoy have none, so a chain enabled there must
supply one.

| Setting | Env var |
|---|---|
| `contract_tron` | `PAYMENTS_CONTRACT_TRON` |
| `contract_bsc` | `PAYMENTS_CONTRACT_BSC` |
| `contract_polygon` | `PAYMENTS_CONTRACT_POLYGON` |
| `contract_ethereum` | `PAYMENTS_CONTRACT_ETHEREUM` |

An empty contract is refused rather than ignored: it matches no transfer, so the
watcher would scan forever and settle nothing.

## Invoices

| Setting | Env var | Default | Meaning |
|---|---|---|---|
| `invoice_ttl_seconds` | `PAYMENTS_INVOICE_TTL_SECONDS` | `1800` | how long an invoice stays payable |
| `grace_seconds` | `PAYMENTS_GRACE_SECONDS` | `3600` | how long after expiry an address is held if it received anything |
| `underpay_tolerance_bps` | `PAYMENTS_UNDERPAY_TOLERANCE_BPS` | `50` | 0.5% short still settles (covers exchange withdrawal fees) |
| `overpay_tolerance_bps` | `PAYMENTS_OVERPAY_TOLERANCE_BPS` | `200` | 2% over still settles, flagged `overpaid` |

Tolerance is deliberately tight on both sides: a generous underpay window lets a
payer settle a $100 invoice with $99, and a generous overpay window hides a
mis-sent amount.

## Thresholds

Expressed in **whole units**, converted through each chain's decimals. Never atom
counts — `1` means 1 USDT whether the token has 6 decimals or 18.

| Setting | Env var | Default | Meaning |
|---|---|---|---|
| `min_credit_usdt` | `PAYMENTS_MIN_CREDIT_USDT` | `1` | dust floor: below this, recorded but never credited |
| `sweep_threshold_usdt` | `PAYMENTS_SWEEP_THRESHOLD_USDT` | `100` | don't pay gas to move less than this |
| `gas_tank_alert_tron` | `PAYMENTS_GAS_TANK_ALERT_TRON` | `20` | in **TRX** |
| `gas_tank_alert_bsc` | `PAYMENTS_GAS_TANK_ALERT_BSC` | `0.01` | in **BNB** |
| `gas_tank_alert_polygon` | `PAYMENTS_GAS_TANK_ALERT_POLYGON` | `1` | in **POL** |
| `gas_tank_alert_ethereum` | `PAYMENTS_GAS_TANK_ALERT_ETHEREUM` | `0.01` | in **ETH** |

The dust floor is capped by the invoice total, so a 0.5 USDT invoice is still
payable — a flat floor above the invoice would make it permanently unpayable.

The gas-tank alert is in each chain's own native coin because the units and the
economics differ by orders of magnitude: a Tron sweep costs ~6.4 TRX, a BSC sweep
a fraction of a cent.

!!! danger "The old atom settings are rejected"
    `PAYMENTS_MIN_CREDIT_ATOMS`, `PAYMENTS_SWEEP_THRESHOLD_ATOMS` and
    `PAYMENTS_GAS_TANK_ALERT_ATOMS` fail at startup with a pointer to the
    replacement. One atom value means a different amount on every chain: `1e6` is
    1 USDT at 6 decimals and `1e-12` USDT at 18.

## Watcher

| Setting | Env var | Default | Meaning |
|---|---|---|---|
| `poll_interval_seconds` | `PAYMENTS_POLL_INTERVAL_SECONDS` | `15` | seconds between passes |
| `reorg_check_depth` | `PAYMENTS_REORG_CHECK_DEPTH` | `64` | how far back to verify block hashes |
| `evm_max_block_range` | `PAYMENTS_EVM_MAX_BLOCK_RANGE` | per chain | `eth_getLogs` width |

Confirmation thresholds are per chain and per network, in the registry — see
[Chains](chains.md). They are not settings, because a wrong value there is a
correctness bug rather than a preference.

## A complete `.env`

```bash
PAYMENTS_BOT_ID=shop
PAYMENTS_NETWORK=mainnet
PAYMENTS_DB_URL=sqlite:///./shop-bot.db

PAYMENTS_EVM_XPUB_BSC=xpub6...
PAYMENTS_TRON_XPUB=xpub6...

PAYMENTS_INVOICE_TTL_SECONDS=1800
PAYMENTS_MIN_CREDIT_USDT=1
PAYMENTS_SWEEP_THRESHOLD_USDT=100
PAYMENTS_GAS_TANK_ALERT_TRON=20
PAYMENTS_GAS_TANK_ALERT_BSC=0.01

PAYMENTS_POLL_INTERVAL_SECONDS=15
PAYMENTS_LOG_LEVEL=INFO
```

The repository's `.env.example` is the same file with comments.
