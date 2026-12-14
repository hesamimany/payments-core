"""Thresholds are amounts, not atom counts.

One global atom constant means a different amount on every chain, because USDT is
6 decimals on Tron/Polygon/Ethereum and **18** on BSC. Both consequences were
live bugs:

* the dust floor (``1_000_000``) was 1 USDT on a 6-decimal chain and 1e-12 USDT
  on BSC, so a 1-atom transfer could settle a BSC invoice;
* the gas-tank alert (``5e16``) was 0.05 BNB — plausible — but on Tron the native
  unit is sun, so 5e16 sun is 50 *billion* TRX. Every real Tron balance is below
  that, so every Tron sweep was skipped forever while the log claimed the tank
  was low.

These tests pin the conversion, not just the values.
"""

from __future__ import annotations

from decimal import Decimal

import pytest

from payments_core.chains.base import ChainAdapter, Transfer
from payments_core.config import CHAINS, get_settings
from payments_core.invoices import create_invoice
from payments_core.ledger import apply_transfers
from payments_core.models import AddressLease, AddressState, Invoice, InvoiceStatus
from payments_core.sweeper import find_candidates, gas_tank_ok

TEST_EVM_XPUB = (
    "xpub6DCoCpSuQZB2jawqnGMEPS63ePKWkwWPH4TU45Q7LPXWuNd8TMtVxRrgjtEshuqpK3mdhaWHPF"
    "sBngh5GFZaM6si3yZdUsT8ddYM3PwnATt"
)


def _settings(**overrides: object):
    base = {"evm_xpub_bsc": TEST_EVM_XPUB}
    base.update(overrides)
    return get_settings(**base)  # type: ignore[arg-type]


# -- conversion ------------------------------------------------------------


def test_the_same_amount_becomes_different_atoms_per_chain():
    settings = _settings()
    assert settings.min_credit_atoms_for("tron") == 1_000_000
    assert settings.min_credit_atoms_for("polygon") == 1_000_000
    assert settings.min_credit_atoms_for("ethereum") == 1_000_000
    # 18 decimals on BSC: the same 1 USDT is 12 orders of magnitude more atoms.
    assert settings.min_credit_atoms_for("bsc") == 10**18


def test_sweep_threshold_converts_per_chain():
    settings = _settings()
    assert settings.sweep_threshold_atoms_for("tron") == 100_000_000
    assert settings.sweep_threshold_atoms_for("bsc") == 100 * 10**18


def test_thresholds_are_overridable_in_whole_units():
    settings = _settings(min_credit_usdt=Decimal("0.25"), sweep_threshold_usdt=Decimal("5"))
    assert settings.min_credit_atoms_for("tron") == 250_000
    assert settings.min_credit_atoms_for("bsc") == 25 * 10**16
    assert settings.sweep_threshold_atoms_for("bsc") == 5 * 10**18


def test_excess_precision_in_a_threshold_is_refused():
    # 0.0000005 USDT cannot be expressed at 6 decimals; rounding it silently
    # would move the dust floor without anyone noticing.
    with pytest.raises(Exception, match=r"precision|decimals"):
        _settings(min_credit_usdt=Decimal("0.0000005")).min_credit_atoms_for("tron")


# -- gas tank --------------------------------------------------------------


def test_gas_tank_is_denominated_in_each_native_coin():
    settings = _settings()
    assert settings.gas_tank_alert_atoms_for("tron") == 20_000_000  # 20 TRX in sun
    assert settings.gas_tank_alert_atoms_for("bsc") == 10**16  # 0.01 BNB in wei
    assert CHAINS["tron"].native_decimals == 6
    assert CHAINS["bsc"].native_decimals == 18


class _BalanceAdapter(ChainAdapter):
    """Adapter that reports a fixed native balance and nothing else."""

    def __init__(self, chain_key: str, balance: int) -> None:
        super().__init__(CHAINS[chain_key], "https://fake.invalid")
        self.balance = balance

    def latest_block(self) -> int:
        return 1

    def fetch_transfers(
        self, addresses: list[str], from_block: int, to_block: int
    ) -> list[Transfer]:
        return []

    def native_balance(self, address: str) -> int:
        return self.balance


def test_tron_sweep_is_blocked_when_the_tank_is_genuinely_low():
    settings = _settings()
    adapter = _BalanceAdapter("tron", 5_000_000)  # 5 TRX, below the 20 TRX alert
    assert gas_tank_ok(adapter, settings, "TXYZopYRdj2D9XRtbG411XZZ3kM5VkAeBf") is False


def test_tron_sweep_proceeds_on_a_tank_that_used_to_be_rejected():
    """A 100 TRX tank is fine for ~15 sweeps at ~6.4 TRX each.

    The previous global constant (5e16) read 100 TRX as 1e8 sun < 5e16 sun, so
    this address was blocked and every Tron sweep was skipped forever.
    """
    settings = _settings()
    adapter = _BalanceAdapter("tron", 100_000_000)  # 100 TRX in sun
    assert gas_tank_ok(adapter, settings, "TXYZopYRdj2D9XRtbG411XZZ3kM5VkAeBf") is True


def test_evm_gas_tank_still_behaves():
    settings = _settings()
    assert gas_tank_ok(_BalanceAdapter("bsc", 5 * 10**15), settings, "0x" + "11" * 20) is False
    assert gas_tank_ok(_BalanceAdapter("bsc", 5 * 10**16), settings, "0x" + "11" * 20) is True


# -- dust floor ------------------------------------------------------------


def _invoice(session, settings, chain: str, amount: str, address: str, index: int = 0) -> Invoice:
    session.add(
        AddressLease(
            chain=chain,
            network=settings.network,
            address=address,
            derivation_index=index,
            state=AddressState.FREE.value,
            activated=True,
        )
    )
    session.commit()
    invoice = create_invoice(session, settings, bot_id="b", user_id="u", chain=chain, amount=amount)
    session.commit()
    return invoice


def _transfer(invoice: Invoice, atoms: int, tx_id: str = "0xtx1") -> Transfer:
    return Transfer(
        chain=invoice.chain,
        tx_id=tx_id,
        log_index=0,
        from_address="0x" + "11" * 20,
        to_address=invoice.address,
        amount_atoms=atoms,
        block_number=900,
        block_hash="0xblockhash",
        confirmations=1000,
    )


def test_a_one_atom_transfer_cannot_settle_a_bsc_invoice(session):
    """The 18-decimal hole in the old global floor.

    ``min_credit_atoms = 1e6`` meant 1e-12 USDT on BSC, so a single atom cleared
    the floor. It is now 1 USDT on every chain.
    """
    settings = _settings()
    invoice = _invoice(session, settings, "bsc", "5", "0x" + "aa" * 20)

    result = apply_transfers(session, settings, invoice, [_transfer(invoice, 1)])

    assert result.new_status != InvoiceStatus.PAID.value
    assert invoice.credited_atoms == 0


def test_dust_on_bsc_is_below_one_usdt_not_below_one_atom(session):
    settings = _settings()

    # 0.5 USDT against a 5 USDT invoice: recorded, never credited.
    partial = _invoice(session, settings, "bsc", "5", "0x" + "bb" * 20, index=0)
    apply_transfers(session, settings, partial, [_transfer(partial, 5 * 10**17, "0xa")])
    assert partial.credited_atoms == 0
    assert partial.received_atoms == 5 * 10**17  # seen, just not credited

    # 1.0 USDT is at the floor, so it settles a 1 USDT invoice.
    exact = _invoice(session, settings, "bsc", "1", "0x" + "b1" * 20, index=1)
    result = apply_transfers(session, settings, exact, [_transfer(exact, 10**18, "0xb")])
    assert result.new_status == InvoiceStatus.PAID.value
    assert exact.credited_atoms == 10**18


def test_the_floor_never_exceeds_the_invoice_itself(session):
    """A 0.5 USDT invoice must still be payable.

    A flat 1 USDT floor would make it permanently unpayable — a worse failure
    than accepting a small transfer. The floor is capped by the invoice total, so
    every invoice at or above 1 USDT behaves exactly as before.
    """
    settings = _settings()
    invoice = _invoice(session, settings, "bsc", "0.5", "0x" + "cc" * 20)

    result = apply_transfers(session, settings, invoice, [_transfer(invoice, 5 * 10**17)])

    assert result.new_status == InvoiceStatus.PAID.value
    assert invoice.credited_atoms == 5 * 10**17


# -- sweeper threshold -----------------------------------------------------


def test_sweep_threshold_is_a_real_amount_on_bsc(session):
    """100 USDT means 100 USDT, not 1e-10 USDT.

    The old global constant made every BSC address "above threshold", so the
    sweeper tried to consolidate dust and paid gas to move nothing.
    """
    settings = _settings()
    small = _invoice(session, settings, "bsc", "50", "0x" + "dd" * 20, index=0)
    big = _invoice(session, settings, "bsc", "150", "0x" + "ee" * 20, index=1)

    for invoice, atoms in ((small, 50 * 10**18), (big, 150 * 10**18)):
        invoice.status = InvoiceStatus.PAID.value
        invoice.received_atoms = atoms
        lease = session.query(AddressLease).filter_by(invoice_id=invoice.id).one()
        lease.state = AddressState.ASSIGNED.value
    session.commit()

    candidates = find_candidates(session, settings, "bsc")
    assert [c.invoice_id for c in candidates] == [big.id]


# -- the old settings are refused, not ignored -----------------------------


def test_atom_denominated_settings_are_rejected_with_a_pointer():
    with pytest.raises(Exception, match="PAYMENTS_MIN_CREDIT_USDT"):
        get_settings(min_credit_atoms=1_000_000)


def test_atom_denominated_sweep_threshold_is_rejected():
    with pytest.raises(Exception, match="PAYMENTS_SWEEP_THRESHOLD_USDT"):
        get_settings(sweep_threshold_atoms=100_000_000)


def test_atom_denominated_gas_alert_is_rejected():
    with pytest.raises(Exception, match="PAYMENTS_GAS_TANK_ALERT"):
        get_settings(gas_tank_alert_atoms=50_000_000_000_000_000)


def test_the_rejection_also_covers_the_environment(monkeypatch):
    # ``extra="ignore"`` would drop the variable and silently fall back to a
    # default; an operator who set it must be told instead.
    monkeypatch.setenv("PAYMENTS_MIN_CREDIT_ATOMS", "1000000")
    with pytest.raises(Exception, match="PAYMENTS_MIN_CREDIT_USDT"):
        get_settings()


def test_a_clean_environment_still_builds(monkeypatch):
    monkeypatch.delenv("PAYMENTS_MIN_CREDIT_ATOMS", raising=False)
    settings = get_settings()
    assert settings.min_credit_usdt == Decimal("1")
    assert settings.sweep_threshold_usdt == Decimal("100")
