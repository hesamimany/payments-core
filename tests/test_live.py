"""Read-only live probes against public testnets.

These exist for one reason: a fixture that invents a field the real API does
not return keeps the mocked suite green over a dead adapter. The Tron adapter
shipped exactly that bug — fixtures carried a ``block`` field that TronGrid had
stopped returning — so every real transfer was dropped and no test noticed.

They never touch funds, never need an API key, and are skipped unless
``PAYMENTS_LIVE=1``:

    PAYMENTS_LIVE=1 .venv/bin/python -m pytest tests/test_live.py -q
"""

from __future__ import annotations

import dataclasses
import os
from decimal import Decimal

import httpx
import pytest

from payments_core.chains import build_adapter
from payments_core.chains.base import ChainError
from payments_core.chains.evm import TRANSFER_TOPIC, EvmAdapter
from payments_core.chains.tron import TronAdapter
from payments_core.config import CHAINS, get_settings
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

NILE_TRONGRID = "https://nile.trongrid.io"
NILE_TRONSCAN = "https://nileapi.tronscan.org"
# Tether USD on Tron Nile: 6 decimals, same interface as mainnet USDT.
NILE_USDT = "TXYZopYRdj2D9XRtbG411XZZ3kM5VkAeBf"

BSC_TESTNET_RPC = "https://bsc-testnet-rpc.publicnode.com"
# BSC-USD on BSC testnet: 18 decimals, like mainnet BEP20 USDT.
BSC_TESTNET_USDT = "0x337610d27c682E347C9cD60BD4b3b107C9d34dDd"


def _nile_spec():
    return dataclasses.replace(CHAINS["tron"], contract=NILE_USDT)


def _bsc_testnet_spec():
    return dataclasses.replace(CHAINS["bsc"], contract=BSC_TESTNET_USDT, confirmations=25)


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
    adapter = TronAdapter(_nile_spec(), NILE_TRONGRID, api_base=NILE_TRONSCAN)
    try:
        head = adapter.latest_block()
        assert head > 0

        # Discover a real recipient from the feed rather than hard-coding an
        # address that may have gone quiet.
        resp = httpx.get(
            f"{NILE_TRONSCAN}/api/token_trc20/transfers",
            params={"limit": 50, "start": 0, "sort": "-timestamp", "contract_address": NILE_USDT},
            timeout=30,
        )
        # Comfortably below the node head: the Tronscan feed can be a block or
        # two ahead of TronGrid, and probing that race says nothing about the
        # adapter. (In production the watcher re-scans the confirmation window,
        # so a row above the head is picked up on the next pass.)
        candidates = [
            row
            for row in resp.json().get("token_transfers") or []
            if row.get("to_address")
            and row["to_address"] != NILE_USDT
            and isinstance(row.get("block"), int)
            and row["block"] < head - 40
        ]
        assert candidates, "no recent Nile USDT recipient to probe"
        probe = candidates[0]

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
    """The whole path against a real chain: feed -> adapter -> watcher -> ledger.

    The invoice is bound to an address that really received USDT on Nile, so
    this settles without spending anything. Before the adapter fix this test
    would sit at ``pending`` forever, which is exactly what production would do.
    """
    adapter = TronAdapter(_nile_spec(), NILE_TRONGRID, api_base=NILE_TRONSCAN)
    try:
        head = adapter.latest_block()
        resp = httpx.get(
            f"{NILE_TRONSCAN}/api/token_trc20/transfers",
            params={"limit": 200, "start": 0, "sort": "-timestamp", "contract_address": NILE_USDT},
            timeout=30,
        )
        # Old enough to be past the 19-block confirmation window.
        candidates = [
            row
            for row in resp.json().get("token_transfers") or []
            if row.get("to_address")
            and row["to_address"] != NILE_USDT
            and isinstance(row.get("block"), int)
            and row["block"] < head - 40
            and int(row.get("quant") or 0) > 0
        ]
        assert candidates, "no settled Nile USDT transfer to bind an invoice to"
        probe = candidates[0]
        amount = str(Decimal(int(probe["quant"])).scaleb(-6))

        settings = get_settings(
            db_url=f"sqlite:///{tmp_path / 'live.db'}",
            # The pool slot is inserted directly below, so no derivation happens;
            # this only has to be present for the chain to be enabled.
            tron_xpub="xpub-not-derived-in-this-test",
            trongrid=NILE_TRONGRID,
            tronscan=NILE_TRONSCAN,
            invoice_ttl_seconds=86_400,
            min_credit_atoms=1,
        )
        engine = make_engine(settings.db_url)
        init_schema(engine)
        sessions = make_session_factory(engine)

        with sessions() as session:
            # A free pool slot bound to an address that actually received money.
            session.add(
                AddressLease(
                    chain="tron",
                    address=probe["to_address"],
                    derivation_index=0,
                    state=AddressState.FREE.value,
                    activated=True,
                )
            )
            session.commit()

            invoice = create_invoice(
                session,
                settings,
                bot_id="live-test",
                user_id="u1",
                chain="tron",
                amount=amount,
            )
            assert invoice.address == probe["to_address"]
            session.add(ChainCursor(chain="tron", last_block=probe["block"] - 1))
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
        engine.dispose()
    finally:
        adapter.close()


def test_live_bsc_testnet_serves_filtered_getlogs():
    # The default mainnet endpoint (bsc-dataseed) rejects these ranges with
    # -32005, so the watcher would retry forever and settle nothing.
    adapter = EvmAdapter(_bsc_testnet_spec(), BSC_TESTNET_RPC, max_block_range=100)
    try:
        head = adapter.latest_block()
        assert head > 0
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


@pytest.mark.parametrize("chain_key", ["bsc", "polygon", "ethereum"])
def test_live_default_rpc_serves_a_watcher_scan(chain_key):
    """The shipped default endpoint must answer the query the watcher makes.

    Both former defaults failed this: ``bsc-dataseed.binance.org`` answers
    ``-32005 limit exceeded`` for every range and ``polygon-rpc.com`` answers
    ``403 tenant disabled``. Neither raised at startup — the watcher simply
    never settled an invoice on that chain.
    """
    settings = get_settings()
    adapter = build_adapter(chain_key, settings)
    assert isinstance(adapter, EvmAdapter)
    try:
        head = adapter.latest_block()
        assert head > 0
        # Exactly one watcher pass, at the chain's own width.
        adapter.fetch_transfers(
            ["0x000000000000000000000000000000000000dEaD"],
            head - adapter.max_block_range,
            head,
        )
    finally:
        adapter.close()


def test_live_bsc_testnet_usdt_decimals_are_18():
    # The 12-orders-of-magnitude footgun, read off the real contract.
    body = httpx.post(
        BSC_TESTNET_RPC,
        json={
            "jsonrpc": "2.0",
            "id": 1,
            "method": "eth_call",
            "params": [{"to": BSC_TESTNET_USDT, "data": "0x313ce567"}, "latest"],
        },
        timeout=30,
    ).json()
    assert int(body["result"], 16) == 18
