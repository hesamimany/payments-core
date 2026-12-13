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
