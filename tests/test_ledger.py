"""Ledger invariants: idempotency, confirmation gating, reorg rollback, dust.

These are the tests that stand between the package and a double-credit bug.
"""

from __future__ import annotations

from datetime import timedelta

import pytest
from sqlalchemy import select

from payments_core.chains.base import Transfer
from payments_core.invoices import create_invoice, seed_pool
from payments_core.ledger import (
    apply_transfers,
    recompute_invoice,
    record_transfer,
    rollback_orphans,
)
from payments_core.models import (
    EventState,
    Invoice,
    InvoiceStatus,
    PaymentEvent,
    utcnow,
)

BSC = "bsc"
USDT_18 = 10**18


@pytest.fixture()
def invoice(session, settings):
    seed_pool(session, settings, BSC, start_index=0, count=5)
    session.commit()
    inv = create_invoice(
        session,
        settings,
        bot_id="bot-a",
        user_id="user-1",
        chain=BSC,
        amount="100",
    )
    return inv


def transfer(inv: Invoice, *, atoms: int, tx: str = "0xdeadbeef", log_index: int = 0,
             confirmations: int = 30, block: int = 1000) -> Transfer:
    return Transfer(
        chain=BSC,
        tx_id=tx,
        log_index=log_index,
        from_address="0x1111111111111111111111111111111111111111",
        to_address=inv.address,
        amount_atoms=atoms,
        block_number=block,
        block_hash="0xabc",
        confirmations=confirmations,
    )


def test_invoice_created_pending_with_address(invoice):
    assert invoice.status == InvoiceStatus.PENDING.value
    assert invoice.address.startswith("0x")
    assert invoice.expected_atoms == 100 * USDT_18


def test_exact_payment_settles(session, settings, invoice):
    result = apply_transfers(session, settings, invoice, [transfer(invoice, atoms=100 * USDT_18)])
    assert result.new_status == InvoiceStatus.PAID.value
    assert result.credited_atoms == 100 * USDT_18


def test_duplicate_transfer_is_never_credited_twice(session, settings, invoice):
    payload = [transfer(invoice, atoms=100 * USDT_18)]
    apply_transfers(session, settings, invoice, payload)
    first_credit = invoice.credited_atoms

    # Same transfer observed again — a restart, a replayed batch, a second
    # watcher replica. This must be a no-op.
    apply_transfers(session, settings, invoice, payload)
    assert invoice.credited_atoms == first_credit
    assert invoice.status == InvoiceStatus.PAID.value

    events = session.execute(
        select(PaymentEvent).where(PaymentEvent.invoice_id == invoice.id)
    ).scalars().all()
    assert len(events) == 1


def test_partial_payment_does_not_settle(session, settings, invoice):
    result = apply_transfers(session, settings, invoice, [transfer(invoice, atoms=40 * USDT_18)])
    assert result.new_status == InvoiceStatus.PARTIAL.value
    assert invoice.credited_atoms == 0


def test_two_partial_payments_that_sum_to_total_settle(session, settings, invoice):
    apply_transfers(
        session, settings, invoice, [transfer(invoice, atoms=40 * USDT_18, tx="0xaaa")]
    )
    result = apply_transfers(
        session, settings, invoice, [transfer(invoice, atoms=60 * USDT_18, tx="0xbbb", log_index=1)]
    )
    assert result.new_status == InvoiceStatus.PAID.value
    assert invoice.credited_atoms == 100 * USDT_18


def test_below_confirmation_threshold_credits_nothing(session, settings, invoice):
    result = apply_transfers(
        session, settings, invoice, [transfer(invoice, atoms=100 * USDT_18, confirmations=2)]
    )
    assert result.new_status == InvoiceStatus.PENDING.value
    assert invoice.credited_atoms == 0
    assert invoice.received_atoms == 100 * USDT_18  # observed, not credited


def test_overpayment_is_flagged_not_silently_accepted(session, settings, invoice):
    result = apply_transfers(
        session, settings, invoice, [transfer(invoice, atoms=300 * USDT_18)]
    )
    assert result.new_status == InvoiceStatus.OVERPAID.value


def test_dust_does_not_settle_an_invoice(session, settings, invoice):
    # 0.5 USDT, below min_credit_atoms of 1 USDT.
    result = apply_transfers(
        session, settings, invoice, [transfer(invoice, atoms=500_000_000_000_000_000)]
    )
    assert result.new_status != InvoiceStatus.PAID.value
    assert invoice.credited_atoms == 0


def test_a_known_transfer_is_promoted_when_it_gains_confirmations(session, settings, invoice):
    """A payment seen early must settle later, without a second transfer.

    Regression: ``apply_transfers`` skipped a transfer it had already recorded,
    so its confirmation count was never refreshed and it stayed ``detected``
    forever. The watcher's other path (``promote_confirmations``) was handed an
    empty list whenever the transfer was still inside the re-scan window — which
    is exactly when it needs promoting — so nothing could promote it. A payment
    the watcher noticed at block 1 never settled, which is the normal case: it
    polls every 15s and BSC needs 25 blocks.
    """
    first = apply_transfers(
        session, settings, invoice, [transfer(invoice, atoms=100 * USDT_18, confirmations=1)]
    )
    assert first.new_status == InvoiceStatus.PENDING.value
    assert invoice.credited_atoms == 0

    # Same transfer, same tx, same log index — now past the threshold.
    second = apply_transfers(
        session, settings, invoice, [transfer(invoice, atoms=100 * USDT_18, confirmations=30)]
    )
    assert second.new_status == InvoiceStatus.PAID.value
    assert invoice.credited_atoms == 100 * USDT_18

    events = session.execute(
        select(PaymentEvent).where(PaymentEvent.invoice_id == invoice.id)
    ).scalars().all()
    assert len(events) == 1
    assert events[0].state == EventState.CONFIRMED.value
    assert events[0].confirmations == 30


def test_promotion_never_creates_a_second_event(session, settings, invoice):
    """The refresh path must not weaken idempotency."""
    for confirmations in (1, 5, 10, 30, 40):
        apply_transfers(
            session,
            settings,
            invoice,
            [transfer(invoice, atoms=100 * USDT_18, confirmations=confirmations)],
        )
    events = session.execute(
        select(PaymentEvent).where(PaymentEvent.invoice_id == invoice.id)
    ).scalars().all()
    assert len(events) == 1
    assert invoice.credited_atoms == 100 * USDT_18


def test_reorg_rollback_reverses_the_credit(session, settings, invoice):
    apply_transfers(
        session,
        settings,
        invoice,
        [transfer(invoice, atoms=100 * USDT_18, block=500)],
    )
    assert invoice.status == InvoiceStatus.PAID.value

    # The block hash at that height changed: the transfer no longer exists.
    result = rollback_orphans(session, settings, invoice, {500: "0xdifferent"})
    assert result is not None
    assert invoice.status in (InvoiceStatus.PENDING.value, InvoiceStatus.EXPIRED.value)
    assert invoice.credited_atoms == 0

    events = session.execute(
        select(PaymentEvent).where(PaymentEvent.invoice_id == invoice.id)
    ).scalars().all()
    assert all(e.state == EventState.ORPHANED.value for e in events)


def test_reorg_rollback_ignores_matching_hashes(session, settings, invoice):
    apply_transfers(
        session, settings, invoice, [transfer(invoice, atoms=100 * USDT_18, block=500)]
    )
    result = rollback_orphans(session, settings, invoice, {500: "0xabc"})
    assert result is None
    assert invoice.status == InvoiceStatus.PAID.value


def test_late_payment_after_expiry_requires_review(session, settings, invoice):
    invoice.expires_at = utcnow() - timedelta(hours=2)
    session.commit()
    result = apply_transfers(
        session, settings, invoice, [transfer(invoice, atoms=100 * USDT_18)]
    )
    # Money arrived, so it is not "expired"; it is flagged for a human instead
    # of being auto-credited to a user who may have moved on.
    assert result.new_status == InvoiceStatus.EXPIRED_PAID.value


def test_credit_is_recomputed_not_incremented(session, settings, invoice):
    apply_transfers(
        session, settings, invoice, [transfer(invoice, atoms=100 * USDT_18, tx="0x1")]
    )
    before = invoice.credited_atoms
    # Recomputing with no new events must not change the credit.
    result = recompute_invoice(session, settings, invoice)
    session.commit()
    assert invoice.credited_atoms == before
    assert result.new_status == InvoiceStatus.PAID.value


def test_record_transfer_returns_none_on_replay(session, invoice):
    payload = transfer(invoice, atoms=100 * USDT_18)
    first = record_transfer(session, invoice, payload)
    session.commit()
    second = record_transfer(session, invoice, payload)
    assert first is not None
    assert second is None


def test_same_txid_different_log_index_are_distinct(session, settings, invoice):
    # A batch transfer can pay the same address twice in one transaction.
    apply_transfers(
        session,
        settings,
        invoice,
        [
            transfer(invoice, atoms=50 * USDT_18, tx="0xsame", log_index=0),
            transfer(invoice, atoms=50 * USDT_18, tx="0xsame", log_index=1),
        ],
    )
    assert invoice.status == InvoiceStatus.PAID.value
    assert invoice.credited_atoms == 100 * USDT_18


def test_addresses_are_never_reused_across_invoices(session, settings):
    seed_pool(session, settings, BSC, start_index=0, count=10)
    session.commit()
    addresses = set()
    for i in range(5):
        inv = create_invoice(
            session, settings, bot_id="bot", user_id=f"u{i}", chain=BSC, amount="5"
        )
        addresses.add(inv.address.lower())
    assert len(addresses) == 5
