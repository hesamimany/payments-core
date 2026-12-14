# Security policy

## Reporting

This is a private, single-operator project. If you find a vulnerability, report it
privately to the repository owner. Do not open a public issue.

## Design commitments

Any change to this repository must preserve the following. A patch that breaks
one of these is rejected regardless of how convenient it is.

1. **No private key material in the package.** Only xpubs are consumed. Signing
   lives outside this codebase, on a separate host.
2. **Idempotency is enforced by the database.** `UNIQUE (chain, tx_id,
   log_index)` on `payment_event` is never removed, weakened, or worked around
   with an in-memory "already seen" set.
3. **No credit before confirmation.** An event below the chain's confirmation
   threshold credits nothing.
4. **Credits are derived, never incremented.** `recompute_invoice` is the only
   writer of `credited_atoms`.
5. **Only the canonical contract counts.** Symbol/name are never used to
   identify a token; the contract address is compared against the registry.
6. **An RPC error is never an empty result.** Adapters raise.
7. **Secrets never enter the repository.** `.env`, `xprv*`, `seed*`, `mnemonic*`
   are gitignored. CI runs a secret scan.
8. **Audit rows are append-only.** Nothing updates or deletes `audit_log`.
9. **Load-bearing API fields are validated, never defaulted.** Reading a field
   with a sentinel fallback (`row.get("block", 0)`) produces a record that looks
   valid, fails a filter, and raises nothing. A missing block number, amount or
   log index must raise.
10. **A mocked fixture may not invent a field the API does not return.** Every
    adapter fixture traces to a recorded real response, and `tests/test_live.py`
    reads the same endpoints for real. A fixture that drifts turns the suite
    green over a dead adapter.
11. **Addresses are normalised per chain, never generically.** EVM is
    case-insensitive; Tron base58 is not. Lower-casing a Tron address yields an
    invalid string, so a chain-agnostic `.lower()` in shared code is a bug.
12. **A row that carries money records the network it belongs to.** Mainnet and
    testnet share chain *names* but not token contracts. Resolving an invoice's
    contract from current settings lets one config change re-point a live invoice
    at a worthless token. Specs are resolved from `invoice.network`.
13. **An empty token contract is refused, not ignored.** It matches no transfer,
    so a chain enabled without one scans forever and settles nothing, silently.
14. **Credentials are per provider.** The TronGrid key and the Tronscan key are
    separate settings and separate HTTP clients; neither is sent to the other.
15. **Thresholds are amounts, never atom counts.** A threshold stored in atoms
    means a different amount on every chain, because decimals differ. Convert
    through `spec.decimals` at the point of use, and reject superseded settings
    loudly rather than letting `extra="ignore"` drop them.
16. **Every bot gets a disjoint address namespace.** Bots share a seed and
    therefore an address space; a bot whose lease table starts empty derives
    index 0, which on a shared xpub is the same address another bot hands out. One
    payment then settles an invoice in both databases. `PAYMENTS_DERIVATION_OFFSET`
    partitions it, and both `doctor` and the watcher say the namespace out loud at
    startup because nothing can inspect another bot's database.
17. **A transfer already recorded is refreshed, never skipped.** Skipping it
    froze its confirmation count, so a payment the watcher noticed before it was
    confirmed never settled — and nothing raised. Idempotency comes from the
    uniqueness constraint, not from ignoring what is already known.

## Handling secrets

* Generate the wallet offline. The seed exists on paper and nowhere else.
* `xpub` goes to the bots and the watcher. `xprv` goes to the sweeper host only.
* `chmod 600 .env`, owned by the service user. Never in a container image.
* If a bot token leaks: rotate it. The token alone cannot move funds.
* If an xprv leaks: the wallet is compromised. Move funds to a new seed
  immediately; there is no revocation.

## Dependency surface

`sqlalchemy`, `httpx`, `pydantic`, `pydantic-settings`, `bip-utils`. Each is
pinned to a lower bound only, so run `uv pip compile` / `pip-audit` on a
schedule. `bip-utils` is the only dependency that touches key material and it is
used strictly in public-derivation mode.
