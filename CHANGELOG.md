# Changelog

All notable changes. Version numbers follow [SemVer](https://semver.org/):
`0.x` is pre-1.0, so a minor bump may break the API.

## [Unreleased]

## [0.1.1] — documentation

No library changes. `src/` is identical to 0.1.0; this release exists so the PyPI
page carries the documentation that was written after 0.1.0 shipped.

* **Documentation site** at <https://hesamimany.github.io/payments-core/> — install,
  quickstart, seed → xpubs, watching, multiple bots, testnet, going live, Python
  API, settings, chains, CLI, plus the operations guide and threat model. Built
  with MkDocs Material in strict mode.
* **README rewritten** as a landing page: badges, a three-step quickstart, a
  documentation index, and the guarantees table.
* `payments-core[docs]` extra.
* Test fixtures now warn that the BIP39 reference mnemonic's addresses are public
  and must never be funded.
* Docs devnet tests no longer flake: the index base is randomised per process (the
  chain survives between runs) and keep-alive pooling is disabled (anvil closes
  idle sockets).

## [0.1.0] — first public release

### The library

* `Payments` — one instance per bot, owning its own database, its own `bot_id`,
  its own address namespace, and optionally its own watcher thread.
  `create_invoice`, `view`, `is_settled`, `cancel`, `open_invoices`, `audit`,
  `seed_pool`, `poll_once`, `start_watcher`, `stop_watcher`, `close`.
* `xpubs_from_mnemonic` / `xpub_from_mnemonic` / `seed_fingerprint` — seed phrase
  to account xpubs, verified against the published BIP39/BIP44 test vectors. The
  only place a seed is touched, and it yields xpubs only.
* `payments-core keys` reads a phrase from stdin (never argv) and prints xpubs.
* `payments-core doctor` preflights a configuration: resolved contract, endpoint,
  head, `eth_chainId` against the registry, `decimals()` off the real contract,
  and one real `eth_getLogs` at the chain's own width.
* Runtime dependencies are five: `sqlalchemy`, `httpx`, `pydantic`,
  `pydantic-settings`, `bip-utils`. No web3, no eth-account, no Solidity
  toolchain — the package never signs.

### Chains

* USDT on Tron (TRC20, 6 decimals), BNB Smart Chain (BEP20, **18** decimals),
  Polygon (6), Ethereum (6). Mainnet and testnet registries selected by
  `PAYMENTS_NETWORK`.
* EVM addresses are derived fresh per invoice; Tron leases from a pre-activated
  pool, because an unactivated Tron address cannot receive cleanly.
* Tron discovery uses the Tronscan feed (the only source with a per-transfer
  block number) and TronGrid receipts (the only source of a log index), with
  bounded retries for Tronscan's 3 rps anonymous rate limit.

### Correctness

* Exactly-once crediting enforced by `UNIQUE (network, chain, tx_id, log_index)`,
  not by watcher memory.
* No credit before the chain's confirmation threshold; a payment seen early is
  promoted when it crosses it.
* Reorg rollback by block-hash re-verification, proven against a real reverted
  block on a local devnet.
* Dust floor and sweep threshold expressed as amounts and converted per chain, so
  "1 USDT" means 1 USDT at 6 decimals and at 18.
* Look-alike tokens are ignored: the contract address is compared, never the
  symbol or name.
* An RPC error is never an empty result; adapters raise.
* A refused `eth_getLogs` range is narrowed (honouring the node's own retry hint)
  down to a floor, then raised — never retried forever at the same width.
* Schema version is stamped and an incompatible database fails at startup instead
  of running new code against an old schema.

### Testing

* `155` offline tests, on SQLite and PostgreSQL.
* A `live` suite (`PAYMENTS_LIVE=1`) that reads the public testnets for real and
  settles one invoice end to end on Tron Nile.
* A devnet suite (`PAYMENTS_DEVNET_RPC`) against a local anvil with a throwaway
  ERC20, which is the only place a shallow reorg can be ordered on demand.

### Known limitations

* **No signer.** `sweeper._broadcast` raises by design; moving funds is a separate
  host with a separate key. See `docs/OPERATIONS.md`.
* **No HTTP gateway, no multi-tenant onboarding, no custody, no KYC.** It is a
  library.
* **Tron has no reorg rollback.** A Tron receipt carries no canonical block hash,
  so settlement relies on the 19-block window (~1 minute).
* **Migrations are manual.** `init_schema` creates missing tables and verifies the
  version; it never alters an existing table. `ALTER` statements for a schema
  change are documented in `docs/OPERATIONS.md`.
