"""Read-only live probes against public testnets, driven through the real seam.

These exist for one reason: a fixture that invents a field the real API does not
return keeps the mocked suite green over a dead adapter. The Tron adapter shipped
exactly that bug — fixtures carried a ``block`` field that TronGrid had stopped
returning — so every real transfer was dropped and no test noticed.

They go through ``PAYMENTS_NETWORK=testnet`` and ``build_adapter`` rather than
patching a registry in place, so what is exercised is the configuration an
operator would actually use. Nothing here is ``dataclasses.replace``-d together.

They never touch funds, never need an API key, and are skipped unless
``PAYMENTS_LIVE=1``:

    PAYMENTS_LIVE=1 .venv/bin/python -m pytest tests/test_live.py -q
"""

from __future__ import annotations

import os
from decimal import Decimal

import httpx
import pytest

from payments_core.chains import build_adapter
from payments_core.chains.base import ChainError
from payments_core.chains.evm import TRANSFER_TOPIC, EvmAdapter
from payments_core.chains.tron import TronAdapter
from payments_core.config import TESTNET_CHAINS, get_settings
from payments_core.db import init_schema, make_engine, make_session_factory
from payments_core.invoices import create_invoice
from payments_core.models import AddressLease, AddressState, ChainCursor, Invoice, PaymentEvent
from payments_core.watcher import Watcher

pytestmark = [
    pytest.mark.live,
    pytest.mark.skipif(
        os.environ.get("PAYMENTS_LIVE") != "1",
        reason="set PAYMENTS_LIVE=1 to hit public testnets",
    ),
]

# Read from the registry, not hard-coded: if the profile and these constants ever
# disagree, the profile is what the code uses and the test should say so.
NILE_TRONGRID = "https://nile.trongrid.io"
NILE_TRONSCAN = "https://nileapi.tronscan.org"
NILE_USDT = TESTNET_CHAINS["tron"].contract
BSC_TESTNET_RPC = "https://bsc-testnet-rpc.publicnode.com"
BSC_TESTNET_USDT = TESTNET_CHAINS["bsc"].contract


def _testnet_settings(**overrides: object):
    return get_settings(network="testnet", **overrides)


def _find_settled_transfer(head: int, *, behind: int = 40) -> dict:
    """A real Nile USDT transfer comfortably below the node head.

    Nile produces a block every 3s, so a fixed page of the newest rows can be
    entirely inside the last two minutes — and the confirmation window is 19
    blocks. Page backwards until a row is old enough; never assume one page is.
    """
    start = 0
    for _ in range(10):
        resp = httpx.get(
            f"{NILE_TRONSCAN}/api/token_trc20/transfers",
            params={
                "limit": 200,
                "start": start,
                "sort": "-timestamp",
                "contract_address": NILE_USDT,
            },
            timeout=30,
        )
        rows = resp.json().get("token_transfers") or []
        if not rows:
            break
        candidates = [
            row
            for row in rows
            if row.get("to_address")
            and row["to_address"] != NILE_USDT
            and isinstance(row.get("block"), int)
            and row["block"] < head - behind
            and int(row.get("quant") or 0) > 0
        ]
        if candidates:
            return candidates[-1]  # oldest in the page: furthest past the window
        start += len(rows)
    raise AssertionError("no settled Nile USDT transfer found while paging back")


def test_live_the_profile_points_at_the_endpoints_it_claims():
    settings = _testnet_settings()
    assert settings.rpc_for("tron") == NILE_TRONGRID
    assert settings.tronscan_for("tron") == NILE_TRONSCAN
    assert settings.rpc_for("bsc") == BSC_TESTNET_RPC
    assert settings.spec_for("tron").contract == NILE_USDT
    assert settings.spec_for("bsc").contract == BSC_TESTNET_USDT


def test_live_tron_feed_still_carries_block_numbers():
    # The exact field whose absence broke the adapter. If Tronscan drops it,
    # this fails before any invoice silently stops settling.
    resp = httpx.get(
        f"{NILE_TRONSCAN}/api/token_trc20/transfers",
        params={"limit": 20, "start": 0, "sort": "-timestamp", "contract_address": NILE_USDT},
        timeout=30,
    )
    assert resp.status_code == 200
    rows = resp.json().get("token_transfers") or []
    assert rows, "Nile feed returned no rows for USDT"
    for row in rows:
        assert isinstance(row.get("block"), int) and row["block"] > 0, row
        assert "quant" in row and "transaction_id" in row


def test_live_tron_nile_reads_a_real_transfer():
    adapter = build_adapter("tron", _testnet_settings())
    assert isinstance(adapter, TronAdapter)
    assert adapter.spec.contract == NILE_USDT
    try:
        head = adapter.latest_block()
        assert head > 0

        # Discover a real recipient from the feed rather than hard-coding an
        # address that may have gone quiet. Comfortably below the node head: the
        # Tronscan feed can be a block or two ahead of TronGrid, and probing that
        # race says nothing about the adapter. (In production the watcher
        # re-scans the confirmation window, so a row above the head is picked up
        # on the next pass.)
        probe = _find_settled_transfer(head)

        transfers = adapter.fetch_transfers([probe["to_address"]], probe["block"] - 1, head)

        # Before the fix this was always [] for a chain that had received money.
        assert transfers, f"adapter returned no transfers for {probe['to_address']}"
        for transfer in transfers:
            assert transfer.block_number > 0
            assert transfer.log_index >= 0
            assert transfer.amount_atoms > 0
            assert transfer.confirmations >= 0
            assert transfer.block_hash == ""  # Tron receipts expose no block hash
    finally:
        adapter.close()


def test_live_tron_nile_settles_an_invoice_end_to_end(tmp_path):
    """The whole path against a real chain: config -> feed -> watcher -> ledger.

    The invoice is bound to an address that really received USDT on Nile, so this
    settles without spending anything. Before the adapter fix it would sit at
    ``pending`` forever, which is exactly what production would do.
    """
    settings = _testnet_settings(
        db_url=f"sqlite:///{tmp_path / 'live.db'}",
        # The pool slot is inserted directly below, so no derivation happens;
        # this only has to be present for the chain to be enabled.
        tron_xpub="xpub-not-derived-in-this-test",
        invoice_ttl_seconds=86_400,
        min_credit_usdt=Decimal("0.000001"),
    )
    adapter = build_adapter("tron", settings)
    try:
        head = adapter.latest_block()
        # Old enough to be past the 19-block confirmation window.
        probe = _find_settled_transfer(head)
        amount = str(Decimal(int(probe["quant"])).scaleb(-6))

        engine = make_engine(settings.db_url)
        init_schema(engine)
        sessions = make_session_factory(engine)

        with sessions() as session:
            # A free pool slot bound to an address that actually received money.
            session.add(
                AddressLease(
                    chain="tron",
                    network="testnet",
                    address=probe["to_address"],
                    derivation_index=0,
                    state=AddressState.FREE.value,
                    activated=True,
                )
            )
            session.commit()

            invoice = create_invoice(
                session, settings, bot_id="live-test", user_id="u1", chain="tron", amount=amount
            )
            assert invoice.address == probe["to_address"]
            assert invoice.network == "testnet"
            session.add(ChainCursor(network="testnet", chain="tron", last_block=probe["block"] - 1))
            session.commit()
            invoice_id = invoice.id

        watcher = Watcher(settings, adapters={"tron": adapter})
        try:
            counters = watcher.poll_chain("tron")
        finally:
            watcher.close()

        assert counters["transfers"] >= 1, counters

        with sessions() as session:
            settled = session.get(Invoice, invoice_id)
            assert settled is not None
            # The probe address is a busy testnet address, so the confirmation
            # window can hold more than the one transfer we bound to. The point
            # is that real chain money moved this invoice out of `pending`.
            assert settled.received_atoms >= int(probe["quant"])
            assert settled.credited_atoms > 0
            assert settled.status in {"paid", "overpaid"}, (settled.status, counters)
            events = session.query(PaymentEvent).filter(PaymentEvent.invoice_id == invoice_id).all()
            assert events, "no payment_event row was written"
            assert any(e.tx_id == probe["transaction_id"] for e in events)
            for event in events:
                assert event.block_number > 0
                assert event.log_index >= 0
                assert event.network == "testnet"
        engine.dispose()
    finally:
        adapter.close()


def test_live_bsc_testnet_serves_filtered_getlogs():
    # The former mainnet default (bsc-dataseed) rejects these ranges with -32005,
    # so the watcher would retry forever and settle nothing.
    settings = _testnet_settings()
    adapter = build_adapter("bsc", settings)
    assert isinstance(adapter, EvmAdapter)
    assert adapter.rpc_url == BSC_TESTNET_RPC
    try:
        head = adapter.latest_block()
        assert head > 0
        assert adapter.chain_id() == 97
        probe = "0x" + "ef52f7336197da52a5e7bf899019066539ac8cdb"
        body = httpx.post(
            BSC_TESTNET_RPC,
            json={
                "jsonrpc": "2.0",
                "id": 1,
                "method": "eth_getLogs",
                "params": [
                    {
                        "address": BSC_TESTNET_USDT,
                        "fromBlock": hex(head - 100),
                        "toBlock": hex(head),
                        "topics": [TRANSFER_TOPIC, None, ["0" * 24 + probe[2:]]],
                    }
                ],
            },
            timeout=30,
        ).json()
        assert "error" not in body, body
        assert isinstance(body.get("result"), list)

        block_hash = adapter.block_hash(head - 5)
        assert block_hash.startswith("0x") and len(block_hash) == 66
    except ChainError as exc:  # pragma: no cover - live only
        pytest.fail(f"BSC testnet endpoint failed: {exc}")
    finally:
        adapter.close()


def test_live_bsc_testnet_usdt_decimals_are_18():
    # The 12-orders-of-magnitude footgun, read off the real contract through the
    # adapter the watcher uses — not from a bare RPC call the code never makes.
    adapter = build_adapter("bsc", _testnet_settings())
    assert isinstance(adapter, EvmAdapter)
    try:
        assert adapter.token_decimals() == 18
        assert adapter.spec.decimals == 18
    finally:
        adapter.close()


@pytest.mark.parametrize("chain_key", ["bsc", "polygon", "ethereum"])
def test_live_mainnet_default_rpc_serves_a_watcher_scan(chain_key):
    """The shipped default endpoint must answer the query the watcher makes.

    Both former defaults failed this: ``bsc-dataseed.binance.org`` answers
    ``-32005 limit exceeded`` for every range and ``polygon-rpc.com`` answers
    ``403 tenant disabled``. Neither raised at startup — the watcher simply
    never settled an invoice on that chain.
    """
    adapter = build_adapter(chain_key, get_settings(network="mainnet"))
    assert isinstance(adapter, EvmAdapter)
    try:
        head = adapter.latest_block()
        assert head > 0
        assert adapter.chain_id() == adapter.spec.chain_id
        assert adapter.token_decimals() == adapter.spec.decimals
        # Exactly one watcher pass, at the chain's own width.
        adapter.fetch_transfers(
            ["0x000000000000000000000000000000000000dEaD"],
            head - adapter.max_block_range,
            head,
        )
    finally:
        adapter.close()


def test_live_testnet_profile_refuses_to_guess_a_missing_contract():
    # Sepolia and Amoy have no canonical USDT. An empty contract must fail loudly
    # rather than silently watch nothing.
    settings = _testnet_settings(evm_xpub_polygon="xpub-not-used")
    with pytest.raises(ChainError, match="PAYMENTS_CONTRACT_POLYGON"):
        build_adapter("polygon", settings)
