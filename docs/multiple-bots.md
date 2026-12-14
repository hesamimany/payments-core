# Multiple bots

The deployment shape this library is built for: one bot per process, **one
database per bot**, each importing `payments_core`.

```python
# bot A and bot B run identical code, with different configuration
pay = Payments(get_settings()).init()
pay.start_watcher()
```

| Per bot | Why it is per bot |
|---|---|
| `PAYMENTS_DB_URL` | its own database; no shared write path, no contention |
| `PAYMENTS_BOT_ID` | stamped on every invoice, so an audit row says whose it is |
| `PAYMENTS_DERIVATION_OFFSET` | partitions the address space — see below |
| `PAYMENTS_TRON_XPUB` / `PAYMENTS_EVM_XPUB_*` | may be shared, if offsets are disjoint |

Separate databases make the bots independent in every respect except one, and it
is the one that costs money.

## The address-namespace rule

Bots that share a seed share an **address space**. And because each bot has its
own database, each bot's lease table starts empty — so each bot derives index 0,
which on a shared xpub is **the same address**.

Both watchers then scan that address, both see the same transfer, and one payment
settles an invoice in *both* databases: two customers, one payment, two grants of
access. No error, nothing in either bot's logs.

This was reproduced on a real chain, not reasoned about:

```text
botA: 0x9858EfFD232B4033E47d90003D41EC34EcaEda94
botB: 0x9858EfFD232B4033E47d90003D41EC34EcaEda94   <- same address
one 10 USDT transfer  ->
  botA: status=paid     credited=10.0 USDT
  botB: status=paid     credited=10.0 USDT          <- one payment, two grants
```

### Fix 1 — disjoint index blocks (simplest)

```bash
# bot 1
PAYMENTS_BOT_ID=shop     PAYMENTS_DERIVATION_OFFSET=0
# bot 2
PAYMENTS_BOT_ID=games    PAYMENTS_DERIVATION_OFFSET=100000
# bot 3
PAYMENTS_BOT_ID=support  PAYMENTS_DERIVATION_OFFSET=200000
```

Size each block for the bot's lifetime. On EVM a fresh address costs nothing, so
100 000 indices is 100 000 invoices for free. On Tron the pool is what costs
money, so size the block to the pool you will actually pre-activate.

After the fix, the same reproduction:

```text
botA: 0x9858EfFD232B4033E47d90003D41EC34EcaEda94
botB: 0xD838108b95Dcbc849b3206F1745589B62DDF6906   <- distinct
  botA: status=paid      credited=10.0 USDT
  botB: status=pending   credited= 0.0 USDT
```

### Fix 2 — one account xpub per bot (stronger)

Give each bot its own account level:

```bash
payments-core keys --account 1    # bot 2: m/44'/60'/1', m/44'/195'/1'
payments-core keys --account 2    # bot 3
```

That partitions the space one level up. A bot given the wrong offset still cannot
collide with a bot on a different account, so this is the safer option once you
have more than two bots.

### Verifying it

Nothing can inspect another bot's database, so this is a **configuration rule**
and the library states it loudly instead of assuming it:

```bash
PAYMENTS_BOT_ID=games PAYMENTS_DERIVATION_OFFSET=100000 payments-core doctor
```

```text
bot       games
network   MAINNET
db        sqlite:///./games.db
namespace indices 100000+ on this xpub
```

With the default namespace it warns instead:

```text
namespace indices 0+ on this xpub (the default namespace)
          WARNING: default namespace. If another bot shares this xpub,
          set PAYMENTS_DERIVATION_OFFSET to a disjoint base per bot
          (0, 100000, 200000, ...) — otherwise both hand out the same
          addresses and one payment settles an invoice in each database.
```

The watcher logs the namespace on every start too.

Run `doctor` for every bot after setting it up. If two report the same namespace
and the same xpub, you have the bug.

## If every bot has its own wallet

Then there is nothing to partition: each bot has its own seed, its own xpubs, and
its own address space. Set `PAYMENTS_DERIVATION_OFFSET` to `0` everywhere and
forget this page.

This is the simplest and safest arrangement, and the recommended one if you can
tolerate managing several seeds.

## `bot_id`

`PAYMENTS_BOT_ID` is stamped on every invoice the bot creates. It comes from
settings rather than from the call site, so a bot cannot pass the wrong one by
accident:

```python
pay.create_invoice(user_id="42", chain="bsc", amount="9.99")   # bot_id from settings
```

It is how you tell, in an audit row, which bot an invoice belongs to.

## One database per bot is not optional

You *can* run several bots against one database — `bot_id` is on every row, so
the data model supports it — but then the watcher must serve all of them at once
and every bot's `open_invoices()` sees the others' rows unless you filter. It is
more moving parts for no benefit, and the address namespace becomes a shared
mutable resource.

If you need it anyway: one watcher process for the whole database, and filter by
`bot_id` in your own queries.
