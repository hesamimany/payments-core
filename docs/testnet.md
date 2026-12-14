# Testing on a testnet

Nothing here has to touch real money. `PAYMENTS_NETWORK=testnet` swaps the whole
chain registry — token contracts, endpoints and chain ids — for test chains.

```bash
PAYMENTS_NETWORK=testnet
```

## What you get

| Chain | Test USDT contract | Decimals | Chain id | Endpoint |
|---|---|---|---|---|
| Tron Nile | `TXYZopYRdj2D9XRtbG411XZZ3kM5VkAeBf` | 6 | — | `nile.trongrid.io` |
| BSC testnet | `0x337610d27c682E347C9cD60BD4b3b107C9d34dDd` | **18** | 97 | `bsc-testnet-rpc.publicnode.com` |
| Polygon Amoy | *none — supply your own* | 6 | 80002 | `polygon-amoy-bor-rpc.publicnode.com` |
| Ethereum Sepolia | *none — supply your own* | 6 | 11155111 | `ethereum-sepolia-rpc.publicnode.com` |

Decimals and confirmation counts are **identical to mainnet on purpose**. A
testnet that needed fewer confirmations would hide the timing bug it exists to
catch, and one with different decimals would hide the BSC 18-decimal trap.

## Sepolia and Amoy have no canonical USDT

So a chain enabled there must be given a contract, or startup is refused:

```text
payments-core: polygon: no token contract for testnet; set PAYMENTS_CONTRACT_POLYGON
```

Deploy a throwaway ERC20 with `decimals() == 6` and an open mint, then:

```bash
PAYMENTS_CONTRACT_POLYGON=0xYourTestToken
```

That is also the only way to mint an **exact** invoice amount — including a
deliberate underpayment or overpayment — which no faucet will give you.

## Getting test tokens

| What | Where |
|---|---|
| Nile TRX (for activation + gas) | <https://nileex.io/join/getJoinPage> |
| BSC testnet tBNB | <https://www.bnbchain.org/en/testnet-faucet> |
| Nile test USDT | transfer from another Nile account, or mint if you deployed your own |
| Sepolia / Amoy ETH, POL | Google Cloud Web3 faucet, Alchemy faucet |

## Verify the profile before you use it

```bash
PAYMENTS_NETWORK=testnet PAYMENTS_EVM_XPUB_BSC=xpub6... payments-core doctor
```

```text
network   TESTNET

[tron] Tron Nile (TRC20 test)
  contract      TXYZopYRdj2D9XRtbG411XZZ3kM5VkAeBf
  decimals      6  confirmations 19
  endpoint      https://nile.trongrid.io
  head          73562150
  getLogs       OK at width 1000 (0 rows)

[bsc] BSC testnet (BEP20 test)
  contract      0x337610d27c682E347C9cD60BD4b3b107C9d34dDd
  decimals      18  confirmations 25
  endpoint      https://bsc-testnet-rpc.publicnode.com
  head          148392781
  chain_id      97 (expected 97) OK
  token decimals 18 (expected 18) OK
  getLogs       OK at width 1000 (0 rows)

all checks passed
```

The `chain_id` line is the one that matters most. Point a testnet build at a
mainnet endpoint and it says so:

```text
chain_id      56 (expected 97) MISMATCH
token decimals 0 (expected 18) MISMATCH
2 problem(s):
  - bsc: endpoint is chain 56, but testnet expects 97
```

## Tron on a testnet still needs activation

Nile behaves like mainnet here: an address must be activated before it can
receive cleanly. Seed the pool and fund it with test TRX first.

```bash
payments-core seed-pool --chain tron --count 5
```

Then send test TRX to each printed address. See
[Tron addresses](chains.md#tron-addresses-need-activation).

## Separate database, always

A testnet run must not share a database with production. The rows record their
network, so nothing is *silently* mixed, but two networks in one database means
two cursors, two pools and a much easier way to confuse yourself:

```bash
PAYMENTS_NETWORK=testnet
PAYMENTS_DB_URL=sqlite:///./payments-testnet.db
```

## Switching back

Remove `PAYMENTS_NETWORK=testnet` (or set `mainnet`). Nothing else changes — the
registry, contracts, endpoints and chain ids all follow that one setting.

Invoices already created keep the network they were created on, so flipping the
setting cannot re-point a live invoice at a worthless test token.

## The full end-to-end run

1. `PAYMENTS_NETWORK=testnet`, fresh database, `payments-core doctor` → all checks passed.
2. `payments-core seed-pool --chain tron --count 3`, fund the addresses with test TRX.
3. Start the bot, `/buy`, get an address.
4. Send the exact test USDT amount from a wallet or faucet.
5. Watch the status go `pending` → `paid` within about a minute on Tron, ~75s on BSC.
6. Send a **wrong** amount and confirm it stays `partial`, not `paid`.
7. Send after expiry and confirm it lands in `expired_paid`, not `paid`.

Steps 6 and 7 are the ones worth doing. They are the paths nobody exercises until
a customer does.
