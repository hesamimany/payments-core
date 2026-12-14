"""The mainnet/testnet seam.

A network profile is only real if selecting it by configuration is enough to run
the whole pipeline, so these tests assert exactly that — and assert the guards
that make the two networks unable to contaminate each other.

The dangerous direction is a *testnet* build that still resolves mainnet
constants (the payer is told to send a worthless token to a real invoice) and the
mirror image: a mainnet invoice whose contract gets re-resolved from testnet
settings. Both are covered here.
"""

from __future__ import annotations

import pytest

from payments_core.chains import ChainError, build_adapter
from payments_core.config import (
    CHAINS,
    MAINNET_CHAINS,
    TESTNET_CHAINS,
    chains_for,
    get_settings,
    spec_for,
)
from payments_core.invoices import InvoiceError, cancel_invoice, create_invoice, to_view
from payments_core.models import AddressLease, AddressState, ChainCursor, Invoice
from payments_core.watcher import Watcher

# Same values as conftest: the account-level xpubs of the BIP39 test mnemonic.
# Duplicated rather than imported so this module does not depend on how pytest
# lays out the tests directory.
TEST_EVM_XPUB = (
    "xpub6DCoCpSuQZB2jawqnGMEPS63ePKWkwWPH4TU45Q7LPXWuNd8TMtVxRrgjtEshuqpK3mdhaWHPF"
    "sBngh5GFZaM6si3yZdUsT8ddYM3PwnATt"
)
TEST_TRON_XPUB = (
    "xpub6D1AabNHCupeiLM65ZR9UStMhJ1vCpyV4XbZdyhMZBiJXALQtmn9p42VTQckoHVn8WNqS7dqn"
    "JokZHAHcHGoaQgmv8D45oNUKx6DZMNZBCd"
)


def test_both_networks_cover_the_same_chains():
    assert set(MAINNET_CHAINS) == set(TESTNET_CHAINS)
    assert chains_for("mainnet") is MAINNET_CHAINS
    assert chains_for("testnet") is TESTNET_CHAINS
    assert CHAINS is MAINNET_CHAINS  # backwards-compatible alias


def test_unknown_network_is_rejected():
    with pytest.raises(ValueError, match="unknown network"):
        chains_for("staging")


def test_testnet_contracts_differ_from_mainnet():
    # The whole point of the registry: same chain name, different token.
    for key in ("tron", "bsc"):
        assert TESTNET_CHAINS[key].contract != MAINNET_CHAINS[key].contract
    assert TESTNET_CHAINS["bsc"].chain_id == 97
    assert MAINNET_CHAINS["bsc"].chain_id == 56


def test_derivation_inputs_are_network_invariant():
    # derive_address() and normalise_address() take no network argument, so they
    # resolve coin type and kind from the mainnet registry. That is only safe if
    # those fields never differ between networks — assert it rather than assume.
    for key, mainnet in MAINNET_CHAINS.items():
        testnet = TESTNET_CHAINS[key]
        assert testnet.coin_index == mainnet.coin_index
        assert testnet.kind == mainnet.kind
        assert testnet.address_strategy == mainnet.address_strategy


def test_decimals_match_mainnet_on_every_testnet():
    # A testnet with different decimals would exercise different arithmetic and
    # hide the 18-decimal footgun it exists to catch.
    for key, mainnet in MAINNET_CHAINS.items():
        assert TESTNET_CHAINS[key].decimals == mainnet.decimals


def test_confirmations_match_mainnet_on_every_testnet():
    for key, mainnet in MAINNET_CHAINS.items():
        assert TESTNET_CHAINS[key].confirmations == mainnet.confirmations


def test_endpoints_follow_the_network():
    mainnet = get_settings(network="mainnet")
    testnet = get_settings(network="testnet")
    assert mainnet.rpc_for("bsc") == "https://bsc-rpc.publicnode.com"
    assert testnet.rpc_for("bsc") == "https://bsc-testnet-rpc.publicnode.com"
    assert mainnet.rpc_for("tron") == "https://api.trongrid.io"
    assert testnet.rpc_for("tron") == "https://nile.trongrid.io"
    assert mainnet.tronscan_for("tron") == "https://apilist.tronscanapi.com"
    assert testnet.tronscan_for("tron") == "https://nileapi.tronscan.org"


def test_an_explicit_endpoint_still_wins():
    settings = get_settings(network="testnet", rpc_bsc="https://my-private-node.example")
    assert settings.rpc_for("bsc") == "https://my-private-node.example"


def test_contract_override_applies_to_the_configured_network():
    settings = get_settings(network="testnet", contract_polygon="0x" + "ab" * 20)
    assert settings.spec_for("polygon").contract == "0x" + "ab" * 20
    # And only to that chain.
    assert settings.spec_for("bsc").contract == TESTNET_CHAINS["bsc"].contract


def test_testnets_without_a_canonical_token_are_flagged():
    settings = get_settings(
        network="testnet", evm_xpub_polygon=TEST_EVM_XPUB, evm_xpub_bsc=TEST_EVM_XPUB
    )
    assert settings.missing_contracts() == ["polygon"]

    configured = get_settings(
        network="testnet",
        evm_xpub_polygon=TEST_EVM_XPUB,
        contract_polygon="0x" + "ab" * 20,
    )
    assert configured.missing_contracts() == []


def test_building_an_adapter_without_a_contract_fails_loudly():
    settings = get_settings(network="testnet", evm_xpub_polygon=TEST_EVM_XPUB)
    with pytest.raises(ChainError, match="PAYMENTS_CONTRACT_POLYGON"):
        build_adapter("polygon", settings)


def test_creating_an_invoice_without_a_contract_fails_loudly(session):
    settings = get_settings(network="testnet", evm_xpub_polygon=TEST_EVM_XPUB)
    with pytest.raises(InvoiceError, match="PAYMENTS_CONTRACT_POLYGON"):
        create_invoice(session, settings, bot_id="b", user_id="u", chain="polygon", amount="5")


def test_invoice_records_the_network_it_was_created_on(session):
    settings = get_settings(
        db_url=session.bind.url.render_as_string(hide_password=False),
        network="testnet",
        evm_xpub_bsc=TEST_EVM_XPUB,
    )
    invoice = create_invoice(session, settings, bot_id="b", user_id="u", chain="bsc", amount="5")
    assert invoice.network == "testnet"
    assert invoice.asset == "USDT"


def test_a_network_switch_never_re_points_an_existing_invoice(session):
    """The expensive failure this column exists to prevent.

    An invoice created on mainnet must keep mainnet's contract in the payment
    URI even if the process is later started with PAYMENTS_NETWORK=testnet.
    Otherwise a real invoice tells the payer to send a worthless test token.
    """
    mainnet = get_settings(
        db_url=session.bind.url.render_as_string(hide_password=False),
        evm_xpub_bsc=TEST_EVM_XPUB,
    )
    invoice = create_invoice(session, mainnet, bot_id="b", user_id="u", chain="bsc", amount="5")

    view = to_view(session, invoice)
    assert view.network == "mainnet"
    assert MAINNET_CHAINS["bsc"].contract in view.amount_uri
    assert TESTNET_CHAINS["bsc"].contract not in view.amount_uri


def test_testnet_invoice_carries_the_testnet_contract(session):
    testnet = get_settings(
        db_url=session.bind.url.render_as_string(hide_password=False),
        network="testnet",
        evm_xpub_bsc=TEST_EVM_XPUB,
    )
    invoice = create_invoice(session, testnet, bot_id="b", user_id="u", chain="bsc", amount="5")
    view = to_view(session, invoice)
    assert view.network == "testnet"
    assert TESTNET_CHAINS["bsc"].contract in view.amount_uri


def test_cursor_is_scoped_per_network(session):
    """A mainnet cursor is meaningless as a testnet cursor.

    BSC mainnet is ~139M blocks, BSC testnet ~148M; reusing one as the other
    scans a window that does not exist (or skips the one that does).
    """
    session.add(ChainCursor(network="mainnet", chain="bsc", last_block=139_225_581))
    session.commit()

    mainnet = get_settings(
        db_url=session.bind.url.render_as_string(hide_password=False), evm_xpub_bsc=TEST_EVM_XPUB
    )
    testnet = get_settings(
        db_url=session.bind.url.render_as_string(hide_password=False),
        network="testnet",
        evm_xpub_bsc=TEST_EVM_XPUB,
    )

    mainnet_watcher = Watcher(mainnet)
    testnet_watcher = Watcher(testnet)
    try:
        with mainnet_watcher.sessions() as s:
            assert mainnet_watcher._read_cursor(s, "bsc") == 139_225_581
        with testnet_watcher.sessions() as s:
            assert testnet_watcher._read_cursor(s, "bsc") is None
    finally:
        mainnet_watcher.close()
        testnet_watcher.close()


def test_open_invoices_are_scoped_per_network(session):
    from payments_core.invoices import list_open_invoices

    testnet = get_settings(
        db_url=session.bind.url.render_as_string(hide_password=False),
        network="testnet",
        evm_xpub_bsc=TEST_EVM_XPUB,
    )
    testnet_invoice = create_invoice(
        session, testnet, bot_id="b", user_id="u", chain="bsc", amount="5"
    )

    assert [i.id for i in list_open_invoices(session, "bsc", network="testnet")] == [
        testnet_invoice.id
    ]
    assert list_open_invoices(session, "bsc", network="mainnet") == []


def test_same_xpub_on_two_evm_chains_does_not_collide(session):
    """Every EVM chain shares one address space.

    Index 0 of one xpub is the *same* address on BSC and Polygon, so a global
    UNIQUE(address) made enabling a second EVM chain fail on its first lease.
    """
    settings = get_settings(
        db_url=session.bind.url.render_as_string(hide_password=False),
        evm_xpub_bsc=TEST_EVM_XPUB,
        evm_xpub_polygon=TEST_EVM_XPUB,
    )
    bsc_invoice = create_invoice(
        session, settings, bot_id="b", user_id="u", chain="bsc", amount="5"
    )
    polygon_invoice = create_invoice(
        session, settings, bot_id="b", user_id="u", chain="polygon", amount="5"
    )

    assert bsc_invoice.address.lower() == polygon_invoice.address.lower()
    leases = session.query(AddressLease).all()
    assert {(lease.chain, lease.network) for lease in leases} == {
        ("bsc", "mainnet"),
        ("polygon", "mainnet"),
    }


def test_cancelling_an_evm_invoice_releases_its_address(session):
    """Regression: the release matched on a lower-cased address.

    The lease stores the checksummed address, so the comparison never matched on
    EVM and every expired or cancelled EVM invoice leaked its address as
    ASSIGNED forever.
    """
    settings = get_settings(
        db_url=session.bind.url.render_as_string(hide_password=False), evm_xpub_bsc=TEST_EVM_XPUB
    )
    invoice = create_invoice(session, settings, bot_id="b", user_id="u", chain="bsc", amount="5")
    lease = session.query(AddressLease).filter_by(invoice_id=invoice.id).one()
    assert lease.state == AddressState.ASSIGNED.value

    assert cancel_invoice(session, invoice.id, actor="test") is True

    session.expire_all()
    released = session.get(AddressLease, lease.id)
    assert released is not None
    assert released.state == AddressState.FREE.value
    assert released.invoice_id is None


def test_spec_lookup_is_network_scoped():
    assert spec_for("bsc", "testnet").contract == TESTNET_CHAINS["bsc"].contract
    assert spec_for("bsc").contract == MAINNET_CHAINS["bsc"].contract
    with pytest.raises(ValueError, match="unknown chain"):
        spec_for("dogecoin", "testnet")


def test_tron_xpub_is_not_needed_for_an_evm_only_testnet():
    settings = get_settings(network="testnet", evm_xpub_bsc=TEST_EVM_XPUB)
    assert settings.enabled_chains() == ["bsc"]
    assert settings.xpub_for("bsc") == TEST_EVM_XPUB
    assert settings.xpub_for("tron") is None


def test_tron_testnet_uses_the_nile_contract():
    settings = get_settings(network="testnet", tron_xpub=TEST_TRON_XPUB)
    spec = settings.spec_for("tron")
    assert spec.contract == "TXYZopYRdj2D9XRtbG411XZZ3kM5VkAeBf"
    assert spec.network == "testnet"
    assert spec.decimals == 6
    assert settings.tronscan_for("tron") == "https://nileapi.tronscan.org"


def test_invoice_round_trips_through_the_database_with_its_network(session):
    testnet = get_settings(
        db_url=session.bind.url.render_as_string(hide_password=False),
        network="testnet",
        evm_xpub_bsc=TEST_EVM_XPUB,
    )
    invoice = create_invoice(session, testnet, bot_id="b", user_id="u", chain="bsc", amount="5")
    invoice_id = invoice.id

    session.expire_all()
    reloaded = session.get(Invoice, invoice_id)
    assert reloaded is not None
    assert reloaded.network == "testnet"
