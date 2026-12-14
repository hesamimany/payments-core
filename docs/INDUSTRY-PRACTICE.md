# Industry practice: what a payment integration is expected to get right

Notes on the conventions this package follows, and where each one comes from.
Written because "how do crypto payments normally work" is the actual question
behind most design choices here.

## 1. Never trust the client

The payer's app, screenshot, txid, or claim is not evidence. Only a chain read by
your own watcher settles an invoice. Every commercial gateway works this way, and
every scam against small merchants exploits a human who accepted a screenshot.

Concretely: no code path in this package accepts a txid from a bot or a user. The
bot example actively rejects such messages.

## 2. Unique address per invoice

The alternative — one shared deposit address, matching payments by amount — breaks
the moment two users pay the same amount, and leaks every payment to anyone
watching that address. Fresh derivation (or a leased pool) makes attribution
exact.

The tradeoff on Tron: activation costs ~1.1 TRX per address, so a pool is used
instead of per-invoice derivation. EVM has no such cost, so it derives freely.

## 3. Confirmation thresholds, not zero-conf

Exchanges publish their thresholds and they are the de facto standard:

| Chain | Confirmations | Wall clock |
|---|---|---|
| Tron (TRC20) | 19–20 | ~1 min |
| BNB Smart Chain (BEP20) | 25 | ~75 s |
| Ethereum (ERC20) | 10–12 | ~2–3 min |
| Polygon | 64+ | ~2 min |

Crediting below threshold is how you get "paid twice" — once by the payer, once
by the reorg that erased the transfer.

## 4. Idempotent crediting, enforced in the database

A unique constraint on `(chain, transaction_id, log_index)` is the only
idempotency mechanism that survives process restarts, concurrent replicas, and
replayed batches. Application-level "have I seen this tx" sets do not.

`log_index` matters: one transaction can contain several transfers to the same
address (a batch payout), and they are distinct payments.

## 5. Reorg handling

A confirmed transfer can still be undone, deep enough to matter. Two accepted
approaches:

* re-verify block hashes for a window after settlement (what this package does),
* wait for a "finalized"/"solid" block before crediting at all.

The second is simpler and slower; the first shows users their payment sooner. Do
not do neither.

## 6. Amount tolerance, both directions

* **Under:** exchanges deduct withdrawal fees, so a payer who sends "100 USDT" can
  land 1–30 bps short. Rejecting that loses legitimate sales. A small tolerance
  (50 bps default) fixes it.
* **Over:** a materially larger payment usually means a mistake or a
  social-engineering attempt ("I overpaid, refund the difference to this address").
  Flag it for a human; never auto-refund to an address supplied in chat.

## 7. Dust resistance

Anyone can send 0.000001 USDT to your invoice address. Without a floor, a dust
transfer marks an invoice paid. `PAYMENTS_MIN_CREDIT_USDT` exists for this, and
it is an *amount* converted through each chain's decimals — an atom constant
would mean 1 USDT on one chain and 1e-12 on another.

## 8. Contract allowlist, not symbol matching

Fake USDT tokens are trivial to deploy. Match on contract address. Never on
symbol, never on "it emitted a Transfer event".

## 9. Invoice expiry

An address that lives forever is an address that can be paid by the wrong person
months later. TTL plus a grace window, then the address retires.

Late payment is its own state (`expired_paid`) requiring a human — not an
automatic credit, and not a silent loss.

## 10. Key separation

Three tiers, universally:

* **Hot** — a small balance for operational gas, on a dedicated host.
* **Warm** — the sweeper's key, holds transient balances.
* **Cold** — the seed, offline, touched only to move funds out.

The bots hold none of these. This package goes further than most by shipping *no*
signing code, so the separation is structural rather than a code review rule.

## 11. Sweep thresholds, not per-payment sweeping

Receiving is free; sending is not. On Tron a USDT transfer costs ~6.4 TRX
(~$1.80) to an address that already holds USDT, ~13 TRX to an empty one, or ~1
TRX with rented energy. Sweeping a $5 payment immediately burns a third of it.
Accumulate and sweep above a threshold.

## 12. Audit trail

Every state transition is logged, append-only. The question "why was this user
credited" must be answerable a year later without replaying the chain.

## 13. What "gateway" usually means, and why you probably do not want one yet

A payment *gateway* in the commercial sense (NOWPayments, Cryptomus, Coinbase
Commerce, BTCPay Server) adds: multi-merchant onboarding, API keys, webhooks with
signatures, dashboards, invoicing UI, refund flows, and — for custodial ones —
KYC/AML obligations and an SLA.

For two bots with low volume, none of that earns its keep. What you actually need
is the part that is hard and dangerous: derivation, watching, confirming, and
crediting exactly once. That is this package.

Promote it to a real service when a consumer exists that is not Python — a web
checkout, a mobile app, a third-party merchant. Then wrap `create_invoice` and
`get_status` in HTTP, add an API key per bot, and sign your webhooks with an HMAC
over the raw body plus a timestamp (to prevent replay). Until then, an import is
a better interface than an HTTP call.

## 14. When to stop self-hosting

Self-custody means every operational mistake is unrecoverable: a lost seed, a
sweep to a wrong address, a gas tank that empties mid-sweep. If you would rather
not own that, a hosted processor at ~0.5–1% is genuinely cheap insurance for
small volume. The invoice model here is deliberately provider-shaped
(`create_invoice` → status), so swapping in a processor later is an adapter, not
a rewrite.
