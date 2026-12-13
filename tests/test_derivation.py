"""Derivation must be reproducible and must never need a private key."""

from __future__ import annotations

import pytest

from payments_core.derivation import (
    DerivationError,
    addresses_match,
    derive_address,
    normalise_address,
)
from tests.conftest import TEST_EVM_ADDRESS_0, TEST_EVM_XPUB, TEST_TRON_XPUB


def test_evm_first_address_matches_known_vector():
    # m/44'/60'/0'/0/0 for the BIP39 test mnemonic — publicly verifiable.
    assert derive_address(TEST_EVM_XPUB, "bsc", 0) == TEST_EVM_ADDRESS_0


def test_evm_addresses_are_stable_across_calls():
    first = derive_address(TEST_EVM_XPUB, "bsc", 7)
    second = derive_address(TEST_EVM_XPUB, "bsc", 7)
    assert first == second


def test_evm_distinct_indices_give_distinct_addresses():
    seen = {derive_address(TEST_EVM_XPUB, "bsc", i).lower() for i in range(20)}
    assert len(seen) == 20


def test_same_xpub_yields_same_address_on_every_evm_chain():
    # One EVM address space: the same key controls BSC, Polygon, Ethereum.
    chains = ("bsc", "polygon", "ethereum")
    addresses = {derive_address(TEST_EVM_XPUB, chain, 3) for chain in chains}
    assert len(addresses) == 1


def test_tron_derivation_is_a_valid_base58_address():
    address = derive_address(TEST_TRON_XPUB, "tron", 0)
    assert address.startswith("T")
    assert len(address) == 34


def test_tron_and_evm_xpubs_are_not_interchangeable():
    # Feeding an EVM xpub to the Tron path must not silently produce an address
    # the operator cannot spend from — it should raise or differ.
    evm_as_tron = derive_address(TEST_EVM_XPUB, "tron", 0)
    real_tron = derive_address(TEST_TRON_XPUB, "tron", 0)
    assert evm_as_tron != real_tron


def test_negative_index_rejected():
    with pytest.raises(DerivationError):
        derive_address(TEST_EVM_XPUB, "bsc", -1)


def test_unknown_chain_rejected():
    with pytest.raises(DerivationError):
        derive_address(TEST_EVM_XPUB, "solana", 0)


def test_invalid_xpub_rejected_with_actionable_message():
    with pytest.raises(DerivationError) as excinfo:
        derive_address("xpub_not_a_real_key", "bsc", 0)
    assert "account-level extended public key" in str(excinfo.value)


def test_evm_addresses_compare_case_insensitively():
    upper = "0x9858EFFD232B4033E47D90003D41EC34ECAEda94"
    assert addresses_match("bsc", TEST_EVM_ADDRESS_0, upper)
    assert normalise_address("bsc", upper) == TEST_EVM_ADDRESS_0.lower()


def test_tron_addresses_compare_case_sensitively():
    address = derive_address(TEST_TRON_XPUB, "tron", 0)
    assert normalise_address("tron", address) == address
    assert not addresses_match("tron", address, address.lower())
