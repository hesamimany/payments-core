# Security policy

`payments-core` handles invoice addresses and watches for money. It never holds
spendable key material, but a bug here can still cost someone real funds, so
reports are taken seriously.

## Reporting a vulnerability

**Do not open a public issue for a security problem.**

Use GitHub's private advisory flow:
<https://github.com/hesamimany/payments-core/security/advisories/new>

If you cannot use that, open a public issue that says only *"security report, need
a private channel"* — no details — so the two can be linked.

Please include the version (`payments_core.__version__`), the chain, and the
smallest reproduction you can. "Payments can be credited twice under X" is
actionable; "crypto library insecure" is not.

Expect an acknowledgement within a few days. Single maintainer, no bounty
programme, no SLA beyond good faith.

## Scope

In scope:

* crediting a payment that did not happen, or crediting one twice;
* failing to credit a payment that did happen;
* attributing one payer's transfer to another payer's invoice;
* accepting a look-alike token as USDT;
* leaking key material, an xprv or a seed through code, logs, errors or the CLI;
* a dependency-confusion or supply-chain path into a release.

Out of scope:

* anything requiring the attacker to already control the host, the database, the
  bot token or the RPC endpoint — that is game over by construction;
* the absence of a built-in signer (this library deliberately does not sign);
* rate limits and uptime of public RPC endpoints;
* the tooling under `tests/`, which is not installed by the package.

## Design commitments

A patch that breaks one of these is rejected regardless of how convenient it is.

1. **No private key material in the package.** Only xpubs are consumed. There is
   no signing code and no function that returns a private key. Spending belongs on
   a separate host with a separate key.
2. **Idempotency is enforced by the database.** `UNIQUE (network, chain, tx_id,
   log_index)` on `payment_event` is never removed, weakened, or worked around
   with an in-memory "already seen" set.
3. **No credit before confirmation.** An event below the chain's confirmation
   threshold credits nothing.
4. **Credits are derived, never incremented.** `recompute_invoice` is the only
   writer of `credited_atoms`.
5. **Only the canonical contract counts.** Symbol and name are never used to
   identify a token; the contract address is compared against the registry.
6. **An RPC error is never an empty result.** Adapters raise.
7. **Load-bearing API fields are validated, never defaulted.** Reading a field
   with a sentinel fallback (`row.get("block", 0)`) produces a record that looks
   valid, fails a filter, and raises nothing. A missing block number, amount or
   log index must raise.
8. **A mocked fixture may not invent a field the API does not return.** Every
   adapter fixture traces to a recorded real response, and `tests/test_live.py`
   reads the same endpoints for real.
9. **Addresses are normalised per chain, never generically.** EVM is
   case-insensitive; Tron base58 is not. Lower-casing a Tron address yields an
   invalid string, so a chain-agnostic `.lower()` in shared code is a bug.
10. **A row that carries money records the network it belongs to.** Mainnet and
    testnet share chain *names* but not token contracts. Resolving an invoice's
    contract from current settings lets one config change re-point a live invoice
    at a worthless token. Specs are resolved from `invoice.network`.
11. **An empty token contract is refused, not ignored.** It matches no transfer,
    so a chain enabled without one scans forever and settles nothing, silently.
12. **Credentials are per provider.** The TronGrid key and the Tronscan key are
    separate settings and separate HTTP clients; neither is sent to the other.
13. **Thresholds are amounts, never atom counts.** A threshold stored in atoms
    means a different amount on every chain, because decimals differ. Convert
    through `spec.decimals` at the point of use, and reject superseded settings
    loudly rather than letting `extra="ignore"` drop them.
14. **Every bot gets a disjoint address namespace.** Bots share a seed and
    therefore an address space; a bot whose lease table starts empty derives
    index 0, which on a shared xpub is the same address another bot hands out. One
    payment then settles an invoice in both databases. `PAYMENTS_DERIVATION_OFFSET`
    partitions it, and both `doctor` and the watcher say the namespace out loud at
    startup because nothing can inspect another bot's database.
15. **A transfer already recorded is refreshed, never skipped.** Skipping it
    froze its confirmation count, so a payment the watcher noticed before it was
    confirmed never settled — and nothing raised. Idempotency comes from the
    uniqueness constraint, not from ignoring what is already known.
16. **An incompatible database schema fails at startup**, rather than running new
    code against an old schema that lacks the columns it expects.
17. **A seed phrase is never accepted where an xpub belongs**, and the library
    never persists a seed. `payments-core keys` reads a phrase from stdin (never
    argv) and prints only xpubs.

## Handling secrets

* Generate the wallet offline. The seed exists on paper and nowhere else.
* `payments-core keys` converts a phrase to xpubs once, on a trusted machine.
  Nothing is written to disk and the phrase is not echoed.
* The bot and the watcher get xpubs only. An xprv belongs on the sweeper host
  only — ideally on a hardware wallet rather than on disk.
* `chmod 600 .env`, owned by the service user. Never in a container image.
* If a bot token leaks: rotate it. The token alone cannot move funds.
* If an xprv or seed leaks: the wallet is compromised. Move funds to a new seed
  immediately; there is no revocation.

## Dependency surface

`sqlalchemy`, `httpx`, `pydantic`, `pydantic-settings`, `bip-utils`. Each is
pinned to a lower bound only, so run `pip-audit` on a schedule. `bip-utils` is
the only dependency that touches key material and it is used strictly in
public-derivation mode — this package never calls its signing or private-key
APIs.

Releases are published from CI using PyPI trusted publishing (OIDC), so there is
no long-lived API token to steal.
