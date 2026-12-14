# Chains

The chain registry is the single source of truth for per-chain constants. It
comes in two flavours selected by `PAYMENTS_NETWORK`.

## Mainnet

| Chain | USDT contract | Decimals | Confirmations | Chain id | Address strategy |
|---|---|---|---|---|---|
| Tron | `TR7NHqjeKQxGTCi8q8ZY4pL8otSzgjLj6t` | 6 | 19 | — | pre-activated pool |
| BNB Smart Chain | `0x55d398326f99059fF775485246999027B3197955` | **18** | 25 | 56 | fresh per invoice |
| Polygon | `0xc2132D05D31c914a87C6611C10748AEb04B58e8F` | 6 | 64 | 137 | fresh per invoice |
| Ethereum | `0xdAC17F958D2ee523a2206206994597C13D831ec7` | 6 | 12 | 1 | fresh per invoice |

## Testnet

| Chain | USDT contract | Decimals | Confirmations | Chain id | Endpoint |
|---|---|---|---|---|---|
| Tron Nile | `TXYZopYRdj2D9XRtbG411XZZ3kM5VkAeBf` | 6 | 19 | — | `nile.trongrid.io` |
| BSC testnet | `0x337610d27c682E347C9cD60BD4b3b107C9d34dDd` | 18 | 25 | 97 | `bsc-testnet-rpc.publicnode.com` |
| Polygon Amoy | *none — supply one* | 6 | 64 | 80002 | `polygon-amoy-bor-rpc.publicnode.com` |
| Ethereum Sepolia | *none — supply one* | 6 | 12 | 11155111 | `ethereum-sepolia-rpc.publicnode.com` |

Decimals and confirmation counts are identical across networks on purpose: the
testnet path must exercise the same arithmetic and the same confirmation timing,
or it hides the bug it exists to catch.

## The 18-decimal trap

BEP20 USDT on BSC has **18** decimals. Every other USDT has 6.

`1 USDT` is `1_000_000` atoms at 6 decimals and `1_000_000_000_000_000_000` at 18.
Getting this wrong misprices every BSC invoice by twelve orders of magnitude, and
nothing about the code looks wrong.

Three defences:

1. `decimals` is per chain in the registry, never global.
2. `payments-core doctor` reads `decimals()` off the deployed contract and
   compares it to the registry.
3. Thresholds are whole USDT converted through the chain's decimals, so `1` means
   1 USDT everywhere.

## Address strategies

### EVM — fresh per invoice

Deriving an address costs nothing and needs no setup, so every invoice gets a new
one at the next index. That gives per-invoice privacy and unambiguous attribution:
an address belongs to exactly one invoice.

All EVM chains share one address space, so index 0 of an xpub is the same address
on BSC, Polygon and Ethereum. That is why one xpub serves all of them, and why
leases are unique per `(network, chain, address)` rather than globally.

### Tron addresses need activation

A Tron address must be **activated** before it can be used. The first funder pays
~1.1 TRX to create it, and USDT sent to an unactivated address is the single most
common avoidable support ticket in TRC20 integrations.

So Tron uses a pre-activated pool instead of fresh derivation:

```bash
payments-core seed-pool --chain tron --count 20
```

```text
TUEZSdKsoDHQMeZwihtdoBiN46zxhGWYdH
TVF2Mp9QY7FEGTnr3DBpFLobA6jguHyMvi
...
created 20 leases on tron
```

Then send ~1.1 TRX to each printed address from your wallet. Do this once, up
front. An invoice leases an address from the pool and returns it only after it has
been swept — never while it still holds a payer's money.

If the pool runs dry, `create_invoice` raises with an explicit message rather than
handing out an address that cannot receive.

## Endpoints and their quirks

| Chain | Default endpoint | `eth_getLogs` width | Notes |
|---|---|---|---|
| Tron | `api.trongrid.io` + `apilist.tronscanapi.com` | n/a (pages an address feed) | two providers, two credentials |
| BSC | `bsc-rpc.publicnode.com` | 1000 | caps by **result count** (20 000), not block count |
| Polygon | `polygon-bor-rpc.publicnode.com` | 3000 | generous |
| Ethereum | `ethereum-rpc.publicnode.com` | 2000 | archive requests need a paid token |

A refused range is narrowed automatically, honouring a retry hint if the node
gives one, down to a 10-block floor — then it raises. It never retries the same
width forever, because a watcher that cannot scan must not look idle.

### Tron uses two APIs

- **Discovery**: Tronscan's `/api/token_trc20/transfers`. It is the only public
  feed carrying a per-transfer **block number**, which a block-range scan needs.
  TronGrid's `transactions/trc20` no longer returns one.
- **Event index**: TronGrid's `wallet/gettransactioninfobyid`. Tron exposes no
  event index anywhere, and two transfers to the same address in one transaction
  are two distinct payments. The authoritative index is the position of the
  matching log in the receipt, which is exactly the `logIndex` the uniqueness
  constraint depends on.

Tronscan rate-limits anonymous callers at 3 requests/second and **suspends** them
on breach (HTTP 429, 5–120 seconds). The adapter retries a bounded number of times
honouring `Retry-After`; set `PAYMENTS_TRONSCAN_API_KEY` for anything beyond a
handful of addresses.

The two credentials are separate settings and separate HTTP clients. Neither is
sent to the other provider.

## Reorg handling

EVM chains are reorg-checked every pass, up to `reorg_check_depth` blocks back: a
confirmed event whose block hash no longer matches the canonical chain is marked
`orphaned` and the credit is recomputed.

**Tron has no reorg check.** A Tron receipt carries no canonical block hash, so
settlement relies on the 19-block window (~1 minute, the exchange norm) instead.
This is a documented tradeoff, not an oversight.

## Adding a chain

An EVM chain is a registry entry plus an endpoint:

```python
"arbitrum": ChainSpec(
    key="arbitrum",
    kind="evm",
    coin_index=60,
    decimals=6,
    contract="0x...",          # the canonical USDT on that chain
    confirmations=64,
    address_strategy="fresh",
    native_symbol="ETH",
    label="Arbitrum (ERC20)",
    max_block_range=2000,
    chain_id=42161,
),
```

Then `PAYMENTS_EVM_XPUB_ARBITRUM`, `PAYMENTS_RPC_ARBITRUM` and, if the token
differs on testnet, a `TESTNET_CHAINS` entry. Tron is the only genuinely separate
integration.

!!! warning "Never identify a token by symbol or name"
    Anyone can deploy a contract called `USDT` with 6 decimals and send it to your
    address. The registry compares the **contract address** on every transfer;
    symbol and name are never consulted.
