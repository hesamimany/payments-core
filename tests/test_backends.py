"""Backend parity: the same suite runs on SQLite and, when available, PostgreSQL.

Set ``PAYMENTS_TEST_PG_URL`` to run the PostgreSQL half:

    PAYMENTS_TEST_PG_URL=postgresql+psycopg://payments:pw@127.0.0.1:55440/payments \
        pytest tests/test_backends.py -v

The interesting assertion is the atom round-trip past 2**63: SQLite ``NUMERIC``
would have degraded to a float there, and a 1-atom difference is invisible
until it makes an invoice read "underpaid".
"""

from __future__ import annotations

import os
from decimal import Decimal

import pytest
from sqlalchemy import select, text

from payments_core.chains.base import Transfer
from payments_core.config import get_settings
from payments_core.db import init_schema, make_engine, make_session_factory, write_transaction
from payments_core.invoices import create_invoice, seed_pool
from payments_core.ledger import apply_transfers, recompute_invoice
from payments_core.models import Invoice, InvoiceStatus, PaymentEvent

PG_URL = os.environ.get("PAYMENTS_TEST_PG_URL")
EVM_XPUB = (
    "xpub6DCoCpSuQZB2jawqnGMEPS63ePKWkwWPH4TU45Q7LPXWuNd8TMtVxRrgjtEshuqpK3mdhaWHPF"
    "sBngh5GFZaM6si3yZdUsT8ddYM3PwnATt"
)

BACKENDS = ["sqlite"] + (["postgresql"] if PG_URL else [])


@pytest.fixture(params=BACKENDS)
def backend(request, tmp_path):
    if request.param == "sqlite":
        url = f"sqlite:///{tmp_path / 'parity.db'}"
    else:
        url = PG_URL
        engine = make_engine(url)
        with engine.begin() as conn:
            conn.execute(text("DROP SCHEMA public CASCADE; CREATE SCHEMA public;"))
        engine.dispose()

    settings = get_settings(
        db_url=url,
        evm_xpub_bsc=EVM_XPUB,
        min_credit_usdt=Decimal("1"),
        sweep_threshold_usdt=Decimal("100"),
    )
    engine = make_engine(url)
    init_schema(engine)
    yield request.param, settings, engine, make_session_factory(engine)
    engine.dispose()


def test_atoms_past_int64_round_trip_exactly(backend):
    name, settings, _engine, sessions = backend
    # 1000 USDT at 18 decimals = 1e21, comfortably past 2**63-1.
    huge = 10**21
    with sessions() as session:
        with write_transaction(session):
            seed_pool(session, settings, "bsc", count=1)
        invoice = create_invoice(
            session, settings, bot_id="b", user_id="u", chain="bsc", amount="1000"
        )
        assert invoice.expected_atoms == huge

        transfer = Transfer(
            chain="bsc",
            tx_id="0xparity",
            log_index=0,
            from_address="0x" + "11" * 20,
            to_address=invoice.address,
            amount_atoms=huge,
            block_number=10,
            block_hash="0xabc",
            confirmations=30,
        )
        apply_transfers(session, settings, invoice, [transfer])
        session.commit()

    with sessions() as session:
        stored = session.get(Invoice, invoice.id)
        assert stored.expected_atoms == huge, f"{name}: atom precision lost"
        assert stored.received_atoms == huge
        assert stored.status == InvoiceStatus.PAID.value


def test_replay_is_idempotent_on_every_backend(backend):
    name, settings, _engine, sessions = backend
    with sessions() as session:
        with write_transaction(session):
            seed_pool(session, settings, "bsc", count=1)
        invoice = create_invoice(
            session, settings, bot_id="b", user_id="u", chain="bsc", amount="10"
        )
        transfer = Transfer(
            chain="bsc",
            tx_id="0xdup",
            log_index=0,
            from_address="0x" + "11" * 20,
            to_address=invoice.address,
            amount_atoms=10 * 10**18,
            block_number=10,
            block_hash="0xabc",
            confirmations=30,
        )
        for _ in range(5):
            apply_transfers(session, settings, invoice, [transfer])
        session.commit()

        events = session.execute(
            select(PaymentEvent).where(PaymentEvent.invoice_id == invoice.id)
        ).scalars().all()
        assert len(events) == 1, f"{name}: duplicate event rows"
        assert invoice.credited_atoms == 10 * 10**18, f"{name}: credit was not idempotent"


def test_concurrent_invoices_never_share_an_address(backend):
    _name, settings, _engine, sessions = backend
    with sessions() as session:
        with write_transaction(session):
            seed_pool(session, settings, "bsc", count=20)
        addresses = []
        for i in range(10):
            invoice = create_invoice(
                session, settings, bot_id="b", user_id=f"u{i}", chain="bsc", amount="1"
            )
            addresses.append(invoice.address.lower())
        assert len(set(addresses)) == 10


def test_recompute_is_stable_across_repeated_calls(backend):
    _name, settings, _engine, sessions = backend
    with sessions() as session:
        with write_transaction(session):
            seed_pool(session, settings, "bsc", count=1)
        invoice = create_invoice(
            session, settings, bot_id="b", user_id="u", chain="bsc", amount="10"
        )
        transfer = Transfer(
            chain="bsc",
            tx_id="0xstable",
            log_index=0,
            from_address="0x" + "11" * 20,
            to_address=invoice.address,
            amount_atoms=10 * 10**18,
            block_number=10,
            block_hash="0xabc",
            confirmations=30,
        )
        apply_transfers(session, settings, invoice, [transfer])
        session.commit()
        for _ in range(3):
            recompute_invoice(session, settings, invoice)
            session.commit()
        assert invoice.credited_atoms == 10 * 10**18
        assert invoice.status == InvoiceStatus.PAID.value
