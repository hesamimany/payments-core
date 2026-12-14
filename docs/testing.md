# Testing

Three rungs. Each catches a class of bug the one below cannot, and each has found
a real bug in this repository.

```bash
# L0 — offline, deterministic. Every commit.
.venv/bin/python -m pytest tests/ -q

# L0 on PostgreSQL as well
PAYMENTS_TEST_PG_URL=postgresql+psycopg://payments:pw@127.0.0.1:55420/payments \
  .venv/bin/python -m pytest tests/ -q

# L1 — a local anvil devnet with a real token contract
./tests/devnet/up.sh
PAYMENTS_DEVNET_RPC=http://127.0.0.1:8545 \
  .venv/bin/python -m pytest tests/test_devnet.py -q

# L2 — read-only probes of the public testnets
PAYMENTS_LIVE=1 .venv/bin/python -m pytest tests/test_live.py -q
```

| Rung | What it proves | Cost |
|---|---|---|
| **L0** | logic in isolation, on both database backends | free, offline |
| **L1** | real JSON-RPC, real logs, real confirmations, **real reorgs** | free, local docker |
| **L2** | the real API shapes and the real endpoints | free, needs network |
| **L3** | a real bot end to end | a throwaway bot token |
| **L4** | one 1–2 USDT payment, reconciled by hand | ~$1–2 |

## Why the live suite exists

A fixture that invents a field the API does not return keeps the mocked suite
green over a dead adapter. That is not hypothetical here: TronGrid stopped
returning a per-transfer `block`, every real transfer was silently dropped, and
the mocked tests passed because the fixture carried the field the API no longer
had.

`tests/test_live.py` reads the same endpoints for real and settles one invoice end
to end on Tron Nile. Never delete it.

## The devnet

`tests/devnet/` holds a throwaway ERC20 whose `decimals` is a **constructor
argument**, so one compiled artifact stands in for 6-decimal USDT and 18-decimal
BEP20 USDT. The compiled artifact is committed, so the suite needs no Solidity
compiler.

```bash
./tests/devnet/up.sh          # start anvil on :8545
./tests/devnet/up.sh --stop   # stop it
```

Regenerate the artifact after editing the contract:

```bash
SOLC=./solc .venv/bin/python tests/devnet/build_mock_token.py
```

What only this rung can prove:

- **A reorg.** `evm_snapshot` → pay → confirm → `evm_revert` → mine the height
  back with *different* content → the invoice goes `paid` → `pending` and the
  event becomes `orphaned`. You cannot order a shallow reorg on a public chain.
- **A payment seen before it is confirmed.** The watcher polls every 15s while BSC
  needs 25 blocks, so it always sees a payment early. This rung caught
  `apply_transfers` skipping an already-recorded transfer, which left the event
  `detected` forever and the invoice `pending` with the money on chain.
- **Both decimal widths from the same bytecode**, and an exact amount down to the
  atom — no faucet gives you `12.345678`.
- **Two transfers in one transaction**, the batch-payment shape that `log_index`
  exists to keep distinct.

Two details keep it deterministic on a chain that is shared and append-only:

- every test takes its own derivation index, randomised per process, because the
  devnet survives between runs;
- the first watcher pass happens *before* the payment, as in production, so a
  chain cursor exists.

Run **one** test process per devnet. Two share the chain and mine blocks under
each other.

## What the suite covers

The offline suite (`157` tests) covers, among others:

| Area | Tests |
|---|---|
| money arithmetic | float refusal, excess precision, atoms past 2⁶³, 6 vs 18 decimals |
| derivation | published BIP44 vectors, chain separation, address case rules |
| adapters | log parsing, look-alike tokens, missing API fields, range narrowing |
| ledger | duplicate, partial, unconfirmed, reorg, dust, late payment, replay |
| invoices | address uniqueness, lease release, expiry, network isolation |
| multi-bot | address-namespace collision and its prevention |
| keys | BIP39 vectors, passphrase, seed-in-xpub refusal |
| schema | version stamp, incompatible database fails at startup |

Both SQLite and PostgreSQL, because the atom round-trip past 2⁶³ differs per
backend and a 1-atom difference is invisible until it makes an invoice read
"underpaid".

## Running your own test suite

The library is designed so you can inject a fake chain instead of hitting one:

```python
from payments_core.chains.base import ChainAdapter, Transfer
from payments_core.config import CHAINS
from payments_core.watcher import Watcher

class FakeChain(ChainAdapter):
    def __init__(self, transfers):
        super().__init__(CHAINS["bsc"], "https://fake.invalid")
        self.transfers = transfers

    def latest_block(self):
        return 1000

    def fetch_transfers(self, addresses, from_block, to_block):
        wanted = {a.lower() for a in addresses}
        return [t for t in self.transfers if t.to_address.lower() in wanted]

    def native_balance(self, address):
        return 0

watcher = Watcher(settings, adapters={"bsc": FakeChain([transfer])})
watcher.poll_chain("bsc")
```

Note the `.lower()`: the watcher normalises EVM addresses before handing them to
an adapter. Tron addresses are case-sensitive and must be passed verbatim.

## Guarantees, and the test that enforces each

Every guarantee this library makes is a test, not an intention.

| Guarantee | Mechanism | Test |
|---|---|---|
| A payment is credited at most once | `UNIQUE (network, chain, tx_id, log_index)` + `ON CONFLICT DO NOTHING` | `test_duplicate_transfer_is_never_credited_twice`, `test_replay_is_idempotent_on_every_backend` |
| No credit before confirmation | events below `spec.confirmations` stay `detected` | `test_below_confirmation_threshold_credits_nothing` |
| A payment seen early still settles | a known transfer's confirmations are refreshed and it is promoted | `test_a_known_transfer_is_promoted_when_it_gains_confirmations`, `test_a_payment_below_the_confirmation_window_credits_nothing` |
| A reorged payment is un-credited | block-hash re-verification, credit recomputed from surviving events | `test_reorg_rollback_reverses_the_credit`, `test_a_real_reorg_reverses_a_credited_payment` |
| Two invoices never share an address | row-locked lease allocation | `test_concurrent_invoices_never_share_an_address` |
| Atom precision is exact past 2⁶³ | `AtomAmount` stores canonical decimal strings | `test_atoms_past_int64_round_trip_exactly` |
| An RPC outage is not "no payments" | adapters raise `ChainError`; the loop logs and retries | `test_evm_rpc_error_raises_not_returns_empty` |
| The default endpoint can actually serve the scan | every shipped `PAYMENTS_RPC_*` answers a real watcher pass; a refused range is narrowed, then raised | `test_live_mainnet_default_rpc_serves_a_watcher_scan` |
| A network switch cannot re-point a live invoice | the invoice records its network; specs resolve from it | `test_a_network_switch_never_re_points_an_existing_invoice` |
| Two EVM chains on one xpub work | leases are unique per `(network, chain, address)` | `test_same_xpub_on_two_evm_chains_does_not_collide` |
| A cancelled invoice frees its address | release matches the lease's `invoice_id`, not a case-folded address | `test_cancelling_an_evm_invoice_releases_its_address` |
| Dust cannot settle an invoice | `PAYMENTS_MIN_CREDIT_USDT` floor, converted per chain and capped by the invoice | `test_dust_does_not_settle_an_invoice`, `test_a_one_atom_transfer_cannot_settle_a_bsc_invoice` |
| Thresholds mean the same amount on every chain | whole-unit settings converted through `spec.decimals`; the old `*_ATOMS` names are rejected at startup | `test_the_same_amount_becomes_different_atoms_per_chain`, `test_atom_denominated_settings_are_rejected_with_a_pointer` |
| A look-alike token is not money | contract address compared against the registry | `test_tron_ignores_other_token_contracts` |
| Two bots cannot share an address | `PAYMENTS_DERIVATION_OFFSET` per bot; the collision itself is asserted | `test_two_bots_with_the_same_namespace_hand_out_the_same_address`, `test_two_bots_on_one_xpub_do_not_settle_each_other_s_invoices` |
| A seed is never accepted as an xpub | settings validator, by field name | `test_a_seed_in_an_xpub_setting_is_refused` |
| Bots cannot spend | only xpubs are loaded; no signing code in the package | `test_derivation.py` |

## Continuous integration

`.github/workflows/ci.yml` runs the offline suite on Python 3.11–3.14 against a
PostgreSQL service, plus ruff and a secret scan. The live and devnet suites are
skipped there — they need network and docker, and a flaky external chain must not
turn a good commit red. Run them locally, and before a release.
