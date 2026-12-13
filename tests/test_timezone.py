"""Regression: timezone handling across a reload boundary.

SQLite has no native timezone support. Before ``UtcDateTime``, an invoice
reloaded from disk came back with a naive ``expires_at``, and the first
``now > invoice.expires_at`` comparison raised ``TypeError`` — in production
that would have been every invoice, on the first watcher pass after a restart.

The bug was invisible to in-session tests because the identity map returns the
original aware object. Every test here reloads from a fresh session.
"""

from __future__ import annotations

from datetime import UTC, timedelta

from payments_core.chains.base import Transfer
from payments_core.invoices import create_invoice, expire_due_invoices, seed_pool, to_view
from payments_core.ledger import apply_transfers
from payments_core.models import Invoice, InvoiceStatus, PaymentEvent, utcnow


def test_expires_at_is_timezone_aware_after_reload(session, session_factory, settings):
    with session:
        seed_pool(session, settings, "bsc", count=1)
        session.commit()
        invoice = create_invoice(
            session, settings, bot_id="b", user_id="u", chain="bsc", amount="5"
        )
        invoice_id = invoice.id

    with session_factory() as fresh:
        reloaded = fresh.get(Invoice, invoice_id)
        assert reloaded.expires_at.tzinfo is not None, "naive expires_at after reload"
        assert reloaded.expires_at > utcnow()


def test_created_at_is_utc_after_reload(session, session_factory, settings):
    with session:
        seed_pool(session, settings, "bsc", count=1)
        session.commit()
        invoice = create_invoice(
            session, settings, bot_id="b", user_id="u", chain="bsc", amount="5"
        )
        invoice_id = invoice.id

    with session_factory() as fresh:
        reloaded = fresh.get(Invoice, invoice_id)
        assert reloaded.created_at.tzinfo == UTC


def test_payment_after_reload_does_not_raise(session, session_factory, settings):
    """The exact production path: create, restart, then observe a payment."""
    with session:
        seed_pool(session, settings, "bsc", count=1)
        session.commit()
        invoice = create_invoice(
            session, settings, bot_id="b", user_id="u", chain="bsc", amount="5"
        )
        invoice_id = invoice.id
        address = invoice.address

    with session_factory() as fresh:
        reloaded = fresh.get(Invoice, invoice_id)
        transfer = Transfer(
            chain="bsc",
            tx_id="0xafterreload",
            log_index=0,
            from_address="0x" + "11" * 20,
            to_address=address,
            amount_atoms=5 * 10**18,
            block_number=100,
            block_hash="0xabc",
            confirmations=30,
        )
        result = apply_transfers(fresh, settings, reloaded, [transfer])
        fresh.commit()
        assert result.new_status == InvoiceStatus.PAID.value


def test_expiry_pass_works_after_reload(session, session_factory, settings):
    with session:
        seed_pool(session, settings, "bsc", count=1)
        session.commit()
        invoice = create_invoice(
            session, settings, bot_id="b", user_id="u", chain="bsc", amount="5"
        )
        invoice_id = invoice.id
        invoice.expires_at = utcnow() - timedelta(hours=3)
        session.commit()

    with session_factory() as fresh:
        moved = expire_due_invoices(fresh, settings)
        fresh.commit()
        assert moved == 1
        reloaded = fresh.get(Invoice, invoice_id)
        assert reloaded.status == InvoiceStatus.EXPIRED.value


def test_event_timestamps_are_aware_after_reload(session, session_factory, settings):
    with session:
        seed_pool(session, settings, "bsc", count=1)
        session.commit()
        invoice = create_invoice(
            session, settings, bot_id="b", user_id="u", chain="bsc", amount="5"
        )
        invoice_id = invoice.id
        apply_transfers(
            session,
            settings,
            invoice,
            [
                Transfer(
                    chain="bsc",
                    tx_id="0xts",
                    log_index=0,
                    from_address="0x" + "11" * 20,
                    to_address=invoice.address,
                    amount_atoms=5 * 10**18,
                    block_number=1,
                    block_hash="0xa",
                    confirmations=30,
                )
            ],
        )
        session.commit()

    with session_factory() as fresh:
        event = fresh.query(PaymentEvent).filter_by(invoice_id=invoice_id).one()
        assert event.seen_at.tzinfo is not None
        assert event.confirmed_at is not None and event.confirmed_at.tzinfo is not None


def test_view_renders_after_reload(session, session_factory, settings):
    with session:
        seed_pool(session, settings, "bsc", count=1)
        session.commit()
        invoice = create_invoice(
            session, settings, bot_id="b", user_id="u", chain="bsc", amount="7.5"
        )
        invoice_id = invoice.id

    with session_factory() as fresh:
        view = to_view(fresh, fresh.get(Invoice, invoice_id))
        assert view.expected_human == "7.5"
        assert view.expires_at.tzinfo is not None
