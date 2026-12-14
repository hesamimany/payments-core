# Install

`payments-core` is a plain Python library. Install it into the environment your
bot already uses and import it — there is no daemon to run, no account to create,
and no service to sign up for.

```bash
pip install payments-core
```

```bash
# or with uv
uv pip install payments-core
```

## Requirements

- **Python 3.11+** (tested on 3.11, 3.12, 3.13, 3.14)
- Any OS. SQLite by default, PostgreSQL optional.

Runtime dependencies are five, and that is the whole list:

| Package | Why |
|---|---|
| `sqlalchemy` | the ledger and its transactions |
| `httpx` | chain RPC calls |
| `pydantic` / `pydantic-settings` | typed configuration |
| `bip-utils` | xpub → address derivation (public keys only) |

No web3, no eth-account, no tronpy, no Solidity toolchain. The package never
signs a transaction, so it needs no signing library.

## Database

SQLite works out of the box and is the right default for a single bot on one
host. It runs in WAL mode with `BEGIN IMMEDIATE`, so the watcher thread and your
handlers do not deadlock each other.

For PostgreSQL:

```bash
pip install "payments-core[postgres]"
```

```python
pay = Payments(get_settings(
    db_url="postgresql+psycopg://user:pass@127.0.0.1:5432/shop_bot",
))
```

## From source

```bash
git clone https://github.com/hesamimany/payments-core
cd payments-core
uv pip install -e ".[dev]"
```

## Verify the install

```bash
payments-core --help
```

```text
usage: payments-core [-h]
                     {init-db,seed-pool,create-invoice,show,cancel,audit,watch,doctor,keys,sweep} ...
```

And in Python:

```python
>>> import payments_core
>>> payments_core.__version__
'0.1.0'
```

## Upgrading

A database carries a schema version. If a new release needs a migration and your
database is older, `init_schema` (and therefore `Payments.init()`) **fails at
startup** with an explicit message rather than running new code against an old
schema:

```text
SchemaVersionError: database schema version 1 does not match this package (2).
Point at a fresh database, or follow the migration notes in the operations guide.
```

That is deliberate. `create_all` only creates missing tables — it will happily
leave an old schema running against new code, which is how a ledger silently
loses a column.

Migrations are manual and documented in the [operations guide](OPERATIONS.md).
