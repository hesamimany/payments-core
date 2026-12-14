# Threat model

Written for a two-bot, low-volume, self-custodial deployment. The adversary
assumption is a motivated individual, not a state actor — but the failure modes
below are the same ones that cost larger operators real money.

## Assets, in order of what hurts most

1. **The seed / xprv.** Everything ever received. Loss is total and irreversible.
2. **The sweeper host.** Holds the xprv plus transient balances.
3. **The invoice database.** Corruption here means mis-attributed credit.
4. **The watcher.** Wrong crediting logic silently gives product away.
5. **The bots.** Compromise means fake invoices sent to users, not fund loss.

## Threats and mitigations

### T1 — Seed compromise
*Mitigation:* the seed never touches the bot host or the repo. Bots and watcher
receive an account-level **xpub** only; they can derive every address and spend
none of them. The xprv lives only where the sweeper runs, and ideally behind a
hardware signer. `.gitignore` blocks `xprv*`, `seed*`, `mnemonic*` and `.env`.

*Residual:* the sweeper host is a single point of failure. Use a dedicated
machine, full-disk encryption, no inbound ports, and a destination allowlist
(T6).

### T2 — Double credit
The classic. A watcher restarts mid-batch, replays a range, or a second replica
races the first, and one payment is credited twice.
*Mitigation:* `UNIQUE (chain, tx_id, log_index)` on `payment_event`, written
with `ON CONFLICT DO NOTHING`. Idempotency is a database property, not
application memory. Credits are *recomputed* from the event table, never
incremented in place.

### T3 — Unconfirmed credit / reorg
A payment appears in a block that later disappears. Crediting at 0-conf hands
out product for money that never existed.
*Mitigation:* per-chain confirmation thresholds (Tron 19, BSC 25, Polygon 64,
Ethereum 12). Events below threshold are recorded as `detected` and credit
nothing. Settled invoices are re-verified against canonical block hashes for 24h;
a hash mismatch marks the event `orphaned` and reverses the credit.

*Residual:* deep reorgs beyond the threshold are possible in theory. On Tron
(DPoS, ~19 SR confirmations) and BSC this is not a practical concern at low
volume.

### T4 — Address reuse
Reusing an invoice address lets a second payer's funds land on a settled
invoice, or lets a late payer be credited to the wrong user.
*Mitigation:* row-locked lease allocation; an address is bound to exactly one
invoice. A settled address is not returned to the pool until the sweeper has
emptied it.

*Residual:* Tron's pool means addresses *are* eventually reused after sweeping.
That is a deliberate cost tradeoff — pre-activation costs ~1.1 TRX per address.
The window is closed by only releasing to `FREE` after `SWEPT`.

### T5 — Amount manipulation
Paying $0.01 against a $100 invoice, or overpaying to trigger a confused refund
path.
*Mitigation:* tight tolerance window — default 50 bps under (covers exchange
withdrawal fees) and 200 bps over. Underpayments leave the invoice `partial`
with zero credit. Overpayments settle but are flagged `overpaid` for a human.
Dust below the dust floor is recorded and never settles anything. The floor is
`PAYMENTS_MIN_CREDIT_USDT` converted through the chain's own decimals, capped by
the invoice total so a small invoice stays payable — a flat atom value would be
1 USDT on a 6-decimal chain and 1e-12 USDT on BSC.

### T6 — Sweeper redirected to an attacker address
If an attacker can influence where sweeps go, they take everything.
*Mitigation:* the destination is a required CLI argument and is never read from
the database, a webhook, or user input. No code path derives a sweep destination
from anything a bot or a user controls.

### T7 — Look-alike token ("fake USDT")
Anyone can deploy a contract called USDT and send it to your invoice address.
If the watcher matched by symbol or by "any Transfer event", you would credit
worthless tokens as money.
*Mitigation:* the token **contract address** is compared against the chain
registry on every transfer. Symbol and name are never consulted. Tested in
`test_tron_ignores_other_token_contracts`.

### T7a — Two bots, one payment
Bots are deployed one per database, so nothing in the schema prevents two of them
from handing out the same address: each bot's lease table starts empty and each
derives index 0 from the shared xpub. Both watchers then scan that address, and a
single transfer settles an invoice in *both* databases — two customers granted
access for one payment, with no error and no way to notice from either bot's logs.
*Mitigation:* `PAYMENTS_DERIVATION_OFFSET` gives each bot a disjoint block of the
index space; `doctor` and the watcher print the namespace on every start. The
collision is asserted, deliberately, in
`test_two_bots_with_the_same_namespace_hand_out_the_same_address` so the reason
for the rule cannot be lost, and the prevention in
`test_two_bots_on_one_xpub_do_not_settle_each_other_s_invoices`.

*Residual:* this is a configuration rule, not a database constraint. A bot given
the wrong offset still collides. Per-bot account xpubs (`m/44'/60'/1'`, `/2'`)
partition one level higher and are the recommended setup for more than two bots.

### T7b — Money on chain, invoice never settles
A payment that the watcher observes before it reaches the confirmation threshold
must settle when it crosses it. If the promotion path drops already-recorded
transfers, the event stays `detected` forever, the invoice stays `pending`, and
the user has paid for nothing — with no error anywhere. This is the failure mode
a monitoring dashboard cannot distinguish from "the user has not paid yet".
*Mitigation:* a known transfer refreshes its confirmation count and is promoted
(`apply_transfers`); the reorg pass only ever un-credits on a block-hash
mismatch. Proven against a real chain in
`test_a_payment_below_the_confirmation_window_credits_nothing`.

### T8 — RPC outage read as "no payments"
The dangerous version of an outage is a silent one: the watcher concludes nobody
paid. The most deceptive form is not an outage at all: an endpoint that answers
`eth_blockNumber` and every balance call but refuses `eth_getLogs` for any range
(`-32005 limit exceeded`), or one whose API key was revoked while the hostname
still resolves (`403 tenant disabled`). The process looks healthy and settles
nothing.

*Mitigation:* the shipped endpoints are chosen by running the adapter's own
query against them, and `test_live_default_rpc_serves_a_watcher_scan` runs one
real watcher pass per chain against whatever `PAYMENTS_RPC_*` is configured. A
refused range is narrowed automatically; if the floor is reached the adapter
raises naming the endpoint, rather than retrying the same width forever.
*Mitigation:* adapters raise `ChainError` on any transport, HTTP, or JSON-RPC
error. The loop logs and retries the next cycle; it never treats a failed call as
an empty result. Tested in `test_evm_rpc_error_raises_not_returns_empty`.

### T9 — Fake payment claims to support
A user sends a screenshot, a txid, or a "the exchange says it went through".
*Mitigation:* the bot layer must never accept a user-supplied txid as proof.
Only the watcher's own chain reads settle an invoice. Document this in the bot's
support macros.

### T10 — Late payment on an expired invoice
Paying 3 hours after expiry, then demanding the product — or, worse,
auto-crediting and the user has already gone.
*Mitigation:* `expired_paid` is a distinct state that requires a human. The
invoice is never silently settled after expiry.

### T11 — Precision loss on 18-decimal tokens
`BigInteger` overflows past ~9.2 tokens of an 18-decimal asset; SQLite `NUMERIC`
silently degrades to a float. Either turns an exact payment into "underpaid".
*Mitigation:* `AtomAmount` stores canonical decimal strings and converts in
Python. No SQL aggregate ever touches an amount column. Tested at 1e21 atoms on
both backends.

### T12 — Operator error / audit gaps
"I credited this user, why?" with no answer.
*Mitigation:* `audit_log` is append-only and records every invoice transition,
every confirmation, every orphan, and every sweep. `payments-core audit` tails it.

## Out of scope

* **Sanctions screening / KYC.** Self-custodial receipt has no counterparty
  identification. If you ever sell to a regulated jurisdiction's residents, get
  legal advice — this package will not solve it for you.
* **Tether blacklist events.** USDT contracts can freeze addresses. Not handled;
  if it happens, the funds are stuck and you find out from a support ticket.
* **Chain-level privacy.** Invoice addresses are linkable on-chain by anyone
  watching your wallet. Accept it or use per-invoice wallets.
* **Web/app compromise.** If your bot token leaks, an attacker can send fake
  invoices — but cannot move funds. Rotate the token.
