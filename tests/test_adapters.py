"""Adapter tests against recorded-shape API responses.

No network: ``httpx`` is stubbed with ``respx``. The point is to prove the
parsing and filtering rules, not to prove the chains are up — ``test_live.py``
covers that, because a fixture that invents a field the API does not return
keeps the suite green over a dead adapter.

Every fixture here traces to a real response: the Tron feed rows are Tronscan
``/api/token_trc20/transfers`` (which returns ``block``, ``quant``,
``contractRet``), and the Tron receipts are TronGrid
``wallet/gettransactioninfobyid`` (which returns ``blockNumber``, ``receipt``
and a ``log`` array, and no ``blockID``).
"""

from __future__ import annotations

import itertools
import json

import httpx
import pytest
import respx

from payments_core.chains import build_adapter
from payments_core.chains.base import ChainError
from payments_core.chains.evm import TRANSFER_TOPIC, EvmAdapter
from payments_core.chains.tron import TronAdapter
from payments_core.config import CHAINS, get_settings

BSC = CHAINS["bsc"]
TRON = CHAINS["tron"]
RPC = "https://bsc.test"
TG = "https://tron.test"
FEED = "https://tronscan.test"

INVOICE_ADDRESS = "0x9858EfFD232B4033E47d90003D41EC34EcaEda94"
PAD_INVOICE = "0x000000000000000000000000" + INVOICE_ADDRESS[2:].lower()

# Real Tron addresses and their decoded 20-byte forms.
TRON_INVOICE = "TUEZSdKsoDHQMeZwihtdoBiN46zxhGWYdH"
TRON_INVOICE_HEX = "c8599111f29c1e1e061265b4af93ea1f274ad78a"
TRON_CONTRACT_HEX = "a614f803b6fd780986a42c78ec9c7f77e6ded13c"
TRON_SENDER = "TVF2Mp9QY7FEGTnr3DBpFLobA6jguHyMvi"
TRON_SENDER_HEX = "d3682962027e721c5247a9faf7865fe4a71d5438"


def _log(amount: int, to_padded: str, block: int = 100, log_index: int = 0) -> dict:
    return {
        "address": BSC.contract,
        "topics": [
            TRANSFER_TOPIC,
            "0x000000000000000000000000" + "11" * 20,
            to_padded,
        ],
        "data": hex(amount),
        "blockNumber": hex(block),
        "blockHash": "0xblockhash",
        "transactionHash": "0xtx1",
        "logIndex": hex(log_index),
    }


# -- EVM -------------------------------------------------------------------


def _mock_rpc(
    *,
    head: int = 1000,
    logs: list | None = None,
    error: dict | None = None,
    error_for_range: object | None = None,
    error_above: int = 250,
) -> list[tuple[int, int]]:
    """Dispatch on the JSON-RPC method, and record each getLogs range asked for.

    Returning one canned response per call (``side_effect=[...]``) hides how
    many chunks the adapter actually requests, which is exactly what the range
    handling is about.
    """
    seen: list[tuple[int, int]] = []
    logs = logs or []

    def handler(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.read())
        rid = payload.get("id", 1)
        if error is not None:
            return httpx.Response(200, json={"jsonrpc": "2.0", "id": rid, "error": error})
        if payload["method"] == "eth_blockNumber":
            return httpx.Response(200, json={"jsonrpc": "2.0", "id": rid, "result": hex(head)})
        if payload["method"] == "eth_getLogs":
            params = payload["params"][0]
            low = int(params["fromBlock"], 16)
            high = int(params["toBlock"], 16)
            seen.append((low, high))
            if error_for_range is not None and (high - low + 1) > error_above:
                return httpx.Response(
                    200, json={"jsonrpc": "2.0", "id": rid, "error": error_for_range}
                )
            return httpx.Response(200, json={"jsonrpc": "2.0", "id": rid, "result": logs})
        return httpx.Response(200, json={"jsonrpc": "2.0", "id": rid, "result": "0x0"})

    respx.post(RPC).mock(side_effect=handler)
    return seen


@respx.mock
def test_evm_parses_transfer_log():
    _mock_rpc(logs=[_log(5 * 10**18, PAD_INVOICE)])
    adapter = EvmAdapter(BSC, RPC, max_block_range=1000)
    transfers = adapter.fetch_transfers([INVOICE_ADDRESS], 0, 1000)
    assert len(transfers) == 1
    assert transfers[0].amount_atoms == 5 * 10**18
    assert transfers[0].to_address.lower() == INVOICE_ADDRESS.lower()
    assert transfers[0].confirmations == 1000 - 100 + 1


@respx.mock
def test_evm_ignores_transfers_to_other_addresses():
    _mock_rpc(logs=[_log(5 * 10**18, "0x" + "22" * 20)])
    adapter = EvmAdapter(BSC, RPC, max_block_range=1000)
    assert adapter.fetch_transfers([INVOICE_ADDRESS], 0, 1000) == []


@respx.mock
def test_evm_zero_amount_is_ignored():
    _mock_rpc(logs=[_log(0, PAD_INVOICE)])
    adapter = EvmAdapter(BSC, RPC, max_block_range=1000)
    assert adapter.fetch_transfers([INVOICE_ADDRESS], 0, 1000) == []


@respx.mock
def test_evm_rpc_error_raises_not_returns_empty():
    # An RPC failure must never look like "no payments".
    _mock_rpc(error={"message": "boom"})
    adapter = EvmAdapter(BSC, RPC)

    with pytest.raises(ChainError):
        adapter.latest_block()


@respx.mock
def test_evm_http_500_raises():
    respx.post(RPC).mock(return_value=httpx.Response(500, text="upstream down"))
    adapter = EvmAdapter(BSC, RPC)

    with pytest.raises(ChainError):
        adapter.latest_block()


@respx.mock
def test_evm_chunks_large_block_ranges():
    # 5000 blocks with a 1000-block cap must produce 5 getLogs calls.
    seen = _mock_rpc(head=5000)
    adapter = EvmAdapter(BSC, RPC, max_block_range=1000)
    adapter.fetch_transfers([INVOICE_ADDRESS], 0, 5000)
    assert len(seen) == 5
    assert seen[0] == (1, 1000)
    assert seen[-1] == (4001, 5000)


def test_evm_block_range_default_comes_from_the_chain_registry():
    # One global width is wrong for every chain but one: a width the endpoint
    # accepts is a property of the endpoint, not of the code.
    assert EvmAdapter(CHAINS["bsc"], RPC).max_block_range == CHAINS["bsc"].max_block_range
    assert EvmAdapter(CHAINS["polygon"], RPC).max_block_range == CHAINS["polygon"].max_block_range
    # Each is set from a measured probe, not a shared constant.
    assert CHAINS["polygon"].max_block_range == 3000
    assert CHAINS["ethereum"].max_block_range == 2000
    # An explicit argument still wins, and a settings override beats the registry.
    assert EvmAdapter(CHAINS["bsc"], RPC, max_block_range=7).max_block_range == 7
    settings = get_settings(evm_max_block_range=42)
    adapter = build_adapter("polygon", settings)
    try:
        assert isinstance(adapter, EvmAdapter)
        assert adapter.max_block_range == 42
    finally:
        adapter.close()


@respx.mock
def test_evm_narrows_the_range_when_the_node_rejects_it():
    # bsc-dataseed answers -32005 "limit exceeded" for every width. Retrying the
    # same width forever leaves the watcher stuck and settles nothing.
    seen = _mock_rpc(head=5000, error_for_range={"code": -32005, "message": "limit exceeded"})
    adapter = EvmAdapter(BSC, RPC, max_block_range=1000)
    adapter.fetch_transfers([INVOICE_ADDRESS], 0, 5000)

    widths = [high - low + 1 for low, high in seen]
    # It shrinks until the node accepts, then keeps scanning at the accepted width.
    assert widths[0] == 1000
    assert min(widths) <= 250

    # A rejected attempt is retried from the same start; the *accepted* ranges
    # are what must tile the window with no gap.
    accepted = [r for r in seen if r[1] - r[0] + 1 <= 250]
    assert accepted[0] == (1, 250)
    assert accepted[-1][1] == 5000
    for previous, following in itertools.pairwise(accepted):
        assert following[0] == previous[1] + 1


@respx.mock
def test_evm_honours_the_range_the_node_suggests():
    # publicnode: "query exceeds max results 20000, retry with the range A-B"
    seen = _mock_rpc(
        head=5000,
        error_for_range={
            "code": -32602,
            "message": "query exceeds max results 20000, retry with the range 1001-1200",
        },
    )
    adapter = EvmAdapter(BSC, RPC, max_block_range=1000)
    adapter.fetch_transfers([INVOICE_ADDRESS], 0, 5000)

    # 200 blocks is the node's own advice; halving would have taken two more
    # rejected round-trips to get there. The retry restarts at the block the
    # rejected query started from, so no block is skipped.
    assert seen[0] == (1, 1000)
    assert seen[1] == (1, 200)


@respx.mock
def test_evm_raises_when_even_the_floor_is_refused():
    _mock_rpc(error_for_range={"code": -32005, "message": "limit exceeded"}, error_above=0)
    adapter = EvmAdapter(BSC, RPC, max_block_range=1000)

    with pytest.raises(ChainError, match="refuses eth_getLogs"):
        adapter.fetch_transfers([INVOICE_ADDRESS], 0, 5000)


@respx.mock
def test_evm_does_not_narrow_on_a_non_range_error():
    # A real error must surface immediately, not be retried at ten widths.
    _mock_rpc(error={"code": -32000, "message": "execution reverted"})
    adapter = EvmAdapter(BSC, RPC, max_block_range=1000)

    with pytest.raises(ChainError, match="execution reverted"):
        adapter.fetch_transfers([INVOICE_ADDRESS], 0, 5000)


# -- Tron ------------------------------------------------------------------


def _pad(hex20: str) -> str:
    return "0" * 24 + hex20


def _feed_row(
    *,
    tx: str = "tx1",
    block: int = 990,
    to: str = TRON_INVOICE,
    contract: str = TRON.contract,
    quant: str = "5000000",
    **overrides: object,
) -> dict:
    """A Tronscan ``token_transfers`` row, shape copied from a live Nile response."""
    row: dict = {
        "transaction_id": tx,
        "block": block,
        "block_ts": 1700000000000,
        "from_address": TRON_SENDER,
        "to_address": to,
        "quant": quant,
        "contract_address": contract,
        "confirmed": True,
        "contractRet": "SUCCESS",
        "status": 0,
        "tokenInfo": {"tokenDecimal": 6, "tokenAbbr": "USDT", "tokenName": "Tether USD"},
    }
    row.update(overrides)
    return row


def _receipt(tx: str = "tx1", block: int = 990, logs: list | None = None) -> dict:
    """A TronGrid ``gettransactioninfobyid`` body. No ``blockID``: Tron has none."""
    if logs is None:
        # TronGrid returns topics and the log address without a 0x prefix.
        logs = [
            {
                "address": TRON_CONTRACT_HEX,
                "topics": [
                    TRANSFER_TOPIC.removeprefix("0x"),
                    _pad(TRON_SENDER_HEX),
                    _pad(TRON_INVOICE_HEX),
                ],
                "data": format(5_000_000, "064x"),
            }
        ]
    return {
        "id": tx,
        "blockNumber": block,
        "blockTimeStamp": 1700000000000,
        "receipt": {"result": "SUCCESS"},
        "log": logs,
    }


def _feed(rows: list[dict]) -> httpx.Response:
    return httpx.Response(
        200, json={"total": len(rows), "rangeTotal": len(rows), "token_transfers": rows}
    )


def _mock_head(block: int = 1000) -> None:
    respx.get(f"{TG}/wallet/getnowblock").mock(
        return_value=httpx.Response(200, json={"block_header": {"raw_data": {"number": block}}})
    )


@respx.mock
def test_tron_parses_trc20_transfer():
    _mock_head()
    respx.get(f"{FEED}/api/token_trc20/transfers").mock(return_value=_feed([_feed_row()]))
    receipt_route = respx.post(f"{TG}/wallet/gettransactioninfobyid").mock(
        return_value=httpx.Response(200, json=_receipt())
    )

    adapter = TronAdapter(TRON, TG, api_base=FEED)
    transfers = adapter.fetch_transfers([TRON_INVOICE], 0, 1000)

    assert len(transfers) == 1
    assert transfers[0].amount_atoms == 5_000_000
    assert transfers[0].block_number == 990
    assert transfers[0].confirmations == 11
    assert transfers[0].log_index == 0
    # Tron receipts expose no canonical block hash, so nothing is invented here.
    assert transfers[0].block_hash == ""
    assert receipt_route.called


@respx.mock
def test_tron_ignores_other_token_contracts():
    # A look-alike token sent to an invoice address is not your money.
    _mock_head()
    respx.get(f"{FEED}/api/token_trc20/transfers").mock(
        return_value=_feed([_feed_row(contract="TFakeTokenContract")])
    )
    receipt_route = respx.post(f"{TG}/wallet/gettransactioninfobyid").mock(
        return_value=httpx.Response(200, json=_receipt())
    )

    adapter = TronAdapter(TRON, TG, api_base=FEED)
    assert adapter.fetch_transfers([TRON_INVOICE], 0, 1000) == []
    assert not receipt_route.called


@respx.mock
def test_tron_ignores_outgoing_transfers():
    # `relatedAddress` returns both directions; only incoming is money.
    _mock_head()
    respx.get(f"{FEED}/api/token_trc20/transfers").mock(
        return_value=_feed([_feed_row(to=TRON_SENDER)])
    )

    adapter = TronAdapter(TRON, TG, api_base=FEED)
    assert adapter.fetch_transfers([TRON_INVOICE], 0, 1000) == []


@respx.mock
def test_tron_raises_when_the_feed_omits_the_block_number():
    # Regression: a missing block number used to default to 0, match the
    # block-range filter and disappear. A paid invoice then never settled and
    # nothing was logged. It must raise instead.
    _mock_head()
    row = _feed_row()
    del row["block"]
    respx.get(f"{FEED}/api/token_trc20/transfers").mock(return_value=_feed([row]))

    adapter = TronAdapter(TRON, TG, api_base=FEED)
    with pytest.raises(ChainError, match="no block"):
        adapter.fetch_transfers([TRON_INVOICE], 0, 1000)


@respx.mock
def test_tron_log_index_comes_from_the_receipt_log_position():
    # Two transfers to the same address inside one transaction are two
    # payments. Tron exposes no event_index, so the receipt's log position is
    # the only correct source — inventing 0 would collapse them into one credit.
    _mock_head()
    respx.get(f"{FEED}/api/token_trc20/transfers").mock(
        return_value=_feed(
            [
                _feed_row(tx="tx2", block=991, quant="7000000"),
                _feed_row(tx="tx2", block=991, quant="5000000"),
            ]
        )
    )
    logs = [
        {
            "address": TRON_CONTRACT_HEX,
            "topics": [
                TRANSFER_TOPIC.removeprefix("0x"),
                _pad(TRON_SENDER_HEX),
                _pad(TRON_INVOICE_HEX),
            ],
            "data": format(5_000_000, "064x"),
        },
        {
            "address": TRON_CONTRACT_HEX,
            "topics": [
                TRANSFER_TOPIC.removeprefix("0x"),
                _pad(TRON_SENDER_HEX),
                _pad(TRON_INVOICE_HEX),
            ],
            "data": format(7_000_000, "064x"),
        },
    ]
    receipt_route = respx.post(f"{TG}/wallet/gettransactioninfobyid").mock(
        return_value=httpx.Response(200, json=_receipt(tx="tx2", block=991, logs=logs))
    )

    adapter = TronAdapter(TRON, TG, api_base=FEED)
    transfers = adapter.fetch_transfers([TRON_INVOICE], 0, 1000)

    assert sorted(t.log_index for t in transfers) == [0, 1]
    assert sorted(t.amount_atoms for t in transfers) == [5_000_000, 7_000_000]
    assert receipt_route.call_count == 1  # cached per transaction


@respx.mock
def test_tron_accepts_0x_prefixed_and_bare_hex_topics():
    # TronGrid omits the 0x prefix; comparing raw strings would match nothing
    # and make a valid receipt look like a receipt with no log.
    _mock_head()
    respx.get(f"{FEED}/api/token_trc20/transfers").mock(return_value=_feed([_feed_row()]))
    prefixed = {
        "address": "0x" + TRON_CONTRACT_HEX,
        "topics": [
            TRANSFER_TOPIC,
            "0x" + _pad(TRON_SENDER_HEX),
            "0x" + _pad(TRON_INVOICE_HEX),
        ],
        "data": "0x" + format(5_000_000, "064x"),
    }
    respx.post(f"{TG}/wallet/gettransactioninfobyid").mock(
        return_value=httpx.Response(200, json=_receipt(logs=[prefixed]))
    )

    adapter = TronAdapter(TRON, TG, api_base=FEED)
    transfers = adapter.fetch_transfers([TRON_INVOICE], 0, 1000)
    assert len(transfers) == 1
    assert transfers[0].amount_atoms == 5_000_000


@respx.mock
def test_tron_raises_when_the_receipt_has_no_matching_log():
    _mock_head()
    respx.get(f"{FEED}/api/token_trc20/transfers").mock(return_value=_feed([_feed_row()]))
    respx.post(f"{TG}/wallet/gettransactioninfobyid").mock(
        return_value=httpx.Response(200, json=_receipt(logs=[]))
    )

    adapter = TronAdapter(TRON, TG, api_base=FEED)
    with pytest.raises(ChainError, match="no TRC20 log"):
        adapter.fetch_transfers([TRON_INVOICE], 0, 1000)


@respx.mock
def test_tron_raises_on_feed_receipt_block_mismatch():
    _mock_head()
    respx.get(f"{FEED}/api/token_trc20/transfers").mock(return_value=_feed([_feed_row(block=990)]))
    respx.post(f"{TG}/wallet/gettransactioninfobyid").mock(
        return_value=httpx.Response(200, json=_receipt(block=995))
    )

    adapter = TronAdapter(TRON, TG, api_base=FEED)
    with pytest.raises(ChainError, match="block"):
        adapter.fetch_transfers([TRON_INVOICE], 0, 1000)


@respx.mock
def test_tron_never_sends_the_trongrid_key_to_the_feed():
    # The Tronscan feed is a third party; the TronGrid key must not leak to it.
    seen: list[str | None] = []

    def feed_handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.headers.get("TRON-PRO-API-KEY"))
        return _feed([_feed_row()])

    _mock_head()
    respx.get(f"{FEED}/api/token_trc20/transfers").mock(side_effect=feed_handler)
    respx.post(f"{TG}/wallet/gettransactioninfobyid").mock(
        return_value=httpx.Response(200, json=_receipt())
    )

    adapter = TronAdapter(TRON, TG, "secret-key", api_base=FEED)
    adapter.fetch_transfers([TRON_INVOICE], 0, 1000)
    assert seen == [None]


@respx.mock
def test_tron_sends_the_feed_key_only_to_the_feed():
    # Two providers, two credentials: the Tronscan key must not reach TronGrid.
    grid_headers: list[str | None] = []
    feed_headers: list[str | None] = []

    def feed_handler(request: httpx.Request) -> httpx.Response:
        feed_headers.append(request.headers.get("TRON-PRO-API-KEY"))
        return _feed([_feed_row()])

    def grid_handler(request: httpx.Request) -> httpx.Response:
        grid_headers.append(request.headers.get("TRON-PRO-API-KEY"))
        return httpx.Response(200, json=_receipt())

    _mock_head()
    respx.get(f"{FEED}/api/token_trc20/transfers").mock(side_effect=feed_handler)
    respx.post(f"{TG}/wallet/gettransactioninfobyid").mock(side_effect=grid_handler)

    adapter = TronAdapter(TRON, TG, "grid-key", api_base=FEED, api_key_feed="feed-key")
    adapter.fetch_transfers([TRON_INVOICE], 0, 1000)

    assert feed_headers == ["feed-key"]
    assert grid_headers == ["grid-key"]


@respx.mock
def test_tron_retries_a_rate_limited_feed(monkeypatch):
    # Tronscan suspends anonymous callers at 3 rps. A single 429 must not abort
    # the whole pass, and the retry must be bounded.
    sleeps: list[float] = []
    monkeypatch.setattr("payments_core.chains.tron.time.sleep", sleeps.append)

    _mock_head()
    respx.get(f"{FEED}/api/token_trc20/transfers").mock(
        side_effect=[
            httpx.Response(429, text='{"Error":"request rate exceeded"}'),
            _feed([_feed_row()]),
        ]
    )
    respx.post(f"{TG}/wallet/gettransactioninfobyid").mock(
        return_value=httpx.Response(200, json=_receipt())
    )

    adapter = TronAdapter(TRON, TG, api_base=FEED)
    transfers = adapter.fetch_transfers([TRON_INVOICE], 0, 1000)
    assert len(transfers) == 1
    assert len(sleeps) == 1


@respx.mock
def test_tron_gives_up_after_the_bounded_retries(monkeypatch):
    monkeypatch.setattr("payments_core.chains.tron.time.sleep", lambda _s: None)

    _mock_head()
    respx.get(f"{FEED}/api/token_trc20/transfers").mock(
        return_value=httpx.Response(429, text='{"Error":"request rate exceeded"}')
    )

    adapter = TronAdapter(TRON, TG, api_base=FEED)
    with pytest.raises(ChainError, match="rate-limited"):
        adapter.fetch_transfers([TRON_INVOICE], 0, 1000)


def test_chain_registry_decimals_are_correct():
    # The BSC/BEP20 18-decimal trap, asserted explicitly.
    assert CHAINS["bsc"].decimals == 18
    assert CHAINS["tron"].decimals == 6
    assert CHAINS["polygon"].decimals == 6
    assert CHAINS["ethereum"].decimals == 6


def test_tron_requires_pool_strategy():
    # Tron addresses must be pre-activated; fresh derivation would hand out
    # addresses that cannot send and cost ~1.1 TRX each to activate.
    assert CHAINS["tron"].address_strategy == "pool"
    assert CHAINS["bsc"].address_strategy == "fresh"
