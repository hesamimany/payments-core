"""Money handling: the class of bug that silently over/under-charges."""

from __future__ import annotations

from decimal import Decimal

import pytest

from payments_core.money import (
    AmountError,
    atoms_to_decimal,
    classify_payment,
    compute_amount_atoms,
    decimal_to_atoms,
    format_amount,
    is_within_tolerance,
    parse_decimal,
)


def test_usdt_six_decimals_roundtrip():
    assert decimal_to_atoms("12.5", 6) == 12_500_000
    assert atoms_to_decimal(12_500_000, 6) == Decimal("12.5")


def test_bsc_eighteen_decimals():
    # 1 USDT on BSC is 1e18 atoms — the value that overflows int64 at ~$9.22.
    assert decimal_to_atoms("1", 18) == 10**18
    assert decimal_to_atoms("1000", 18) == 10**21


def test_float_is_refused():
    with pytest.raises(AmountError):
        parse_decimal(1.5)  # type: ignore[arg-type]
    with pytest.raises(AmountError):
        decimal_to_atoms(1.5, 6)  # type: ignore[arg-type]


def test_excess_precision_is_refused_not_truncated():
    with pytest.raises(AmountError):
        decimal_to_atoms("0.0000001", 6)


def test_negative_rejected():
    with pytest.raises(AmountError):
        decimal_to_atoms("-1", 6)


def test_format_amount_never_uses_scientific_notation():
    assert format_amount(10**21, 18) == "1000"
    assert format_amount(1, 6) == "0.000001"
    assert format_amount(0, 6) == "0"


def test_compute_amount_atoms_rounds_up_to_quantum():
    # 10.001 USDT snapped to 0.01 quantum must not round down.
    atoms = compute_amount_atoms("10.001", 6, round_to=10_000)
    assert atoms >= decimal_to_atoms("10.001", 6)
    assert atoms == decimal_to_atoms("10.01", 6)


def test_tolerance_accepts_small_underpay():
    expected = 100_000_000  # 100 USDT
    assert is_within_tolerance(expected - 400_000, expected)  # 0.4% short


def test_tolerance_rejects_material_underpay():
    expected = 100_000_000
    assert not is_within_tolerance(expected - 2_000_000, expected)  # 2% short


def test_tolerance_rejects_material_overpay():
    expected = 100_000_000
    assert not is_within_tolerance(expected * 2, expected)


def test_classify_payment():
    expected = 100_000_000
    assert classify_payment(expected, expected) == "ok"
    assert classify_payment(50_000_000, expected) == "under"
    assert classify_payment(300_000_000, expected) == "over"
    assert classify_payment(0, expected) == "under"
