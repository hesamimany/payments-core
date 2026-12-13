"""Adapter tests against recorded-shape RPC responses.

No network: ``httpx`` is stubbed with ``respx``. The point is to prove the
parsing and filtering rules, not to prove the chains are up.
"""

from __future__ import annotations

import httpx
import pytest
import respx

from payments_core.chains.evm import TRANSFER_TOPIC, EvmAdapter
from payments_core.chains.tron import TronAdapter
from payments_core.config import CHAINS

BSC = CHAINS["bsc"]
TRON = CHAINS["tron"]
RPC = "https://bsc.test"
TG = "https://tron.test"

INVOICE_ADDRESS = "0x9858EfFD232B4033E47d90003D41EC34EcaEda94"
PAD_INVOICE = "0x000000000000000000000000" + INVOICE_ADDRESS[2:].lower()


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


@respx.mock
def test_evm_parses_transfer_log():
    respx.post(RPC).mock(
        side_effect=[
            httpx.Response(200, json={"jsonrpc": "2.0", "id": 1, "result": hex(1000)}),
            httpx.Response(
                200, json={"jsonrpc": "2.0", "id": 2, "result": [_log(5 * 10**18, PAD_INVOICE)]}
            ),
        ]
    )
    adapter = EvmAdapter(BSC, RPC)
    transfers = adapter.fetch_transfers([INVOICE_ADDRESS], 0, 1000)
    assert len(transfers) == 1
    assert transfers[0].amount_atoms == 5 * 10**18
    assert transfers[0].to_address.lower() == INVOICE_ADDRESS.lower()
    assert transfers[0].confirmations == 1000 - 100 + 1


@respx.mock
def test_evm_ignores_transfers_to_other_addresses():
    respx.post(RPC).mock(
        side_effect=[
            httpx.Response(200, json={"jsonrpc": "2.0", "id": 1, "result": hex(1000)}),
            httpx.Response(
                200,
                json={
                    "jsonrpc": "2.0",
                    "id": 2,
                    "result": [_log(5 * 10**18, "0x" + "22" * 20)],
                },
            ),
        ]
    )
    adapter = EvmAdapter(BSC, RPC)
    assert adapter.fetch_transfers([INVOICE_ADDRESS], 0, 1000) == []


@respx.mock
def test_evm_zero_amount_is_ignored():
    respx.post(RPC).mock(
        side_effect=[
            httpx.Response(200, json={"jsonrpc": "2.0", "id": 1, "result": hex(1000)}),
            httpx.Response(200, json={"jsonrpc": "2.0", "id": 2, "result": [_log(0, PAD_INVOICE)]}),
        ]
    )
    adapter = EvmAdapter(BSC, RPC)
    assert adapter.fetch_transfers([INVOICE_ADDRESS], 0, 1000) == []


@respx.mock
def test_evm_rpc_error_raises_not_returns_empty():
    # An RPC failure must never look like "no payments".
    respx.post(RPC).mock(
        return_value=httpx.Response(
            200, json={"jsonrpc": "2.0", "id": 1, "error": {"message": "boom"}}
        )
    )
    adapter = EvmAdapter(BSC, RPC)
    from payments_core.chains.base import ChainError

    with pytest.raises(ChainError):
        adapter.latest_block()


@respx.mock
def test_evm_http_500_raises():
    respx.post(RPC).mock(return_value=httpx.Response(500, text="upstream down"))
    adapter = EvmAdapter(BSC, RPC)
    from payments_core.chains.base import ChainError

    with pytest.raises(ChainError):
        adapter.latest_block()


@respx.mock
def test_evm_chunks_large_block_ranges():
    # 5000 blocks with a 1000-block cap must produce 5 getLogs calls.
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        payload = request.read().decode()
        if "eth_blockNumber" in payload:
            return httpx.Response(200, json={"jsonrpc": "2.0", "id": 1, "result": hex(5000)})
        calls.append(payload)
        return httpx.Response(200, json={"jsonrpc": "2.0", "id": 2, "result": []})

    respx.post(RPC).mock(side_effect=handler)
    adapter = EvmAdapter(BSC, RPC, max_block_range=1000)
    adapter.fetch_transfers([INVOICE_ADDRESS], 0, 5000)
    assert len(calls) == 5


@respx.mock
def test_tron_parses_trc20_transfer():
    respx.get(f"{TG}/wallet/getnowblock").mock(
        return_value=httpx.Response(
            200, json={"block_header": {"raw_data": {"number": 1000}}}
        )
    )
    respx.get(f"{TG}/v1/accounts/TUEZSdKsoDHQMeZwihtdoBiN46zxhGWYdH/transactions/trc20").mock(
        return_value=httpx.Response(
            200,
            json={
                "data": [
                    {
                        "transaction_id": "tx1",
                        "block": 990,
                        "from": "TFrom",
                        "to": "TUEZSdKsoDHQMeZwihtdoBiN46zxhGWYdH",
                        "type": "Transfer",
                        "value": "5000000",
                        "token_info": {"address": TRON.contract, "decimals": 6},
                    }
                ],
                "meta": {},
            },
        )
    )
    adapter = TronAdapter(TRON, TG)
    transfers = adapter.fetch_transfers(["TUEZSdKsoDHQMeZwihtdoBiN46zxhGWYdH"], 0, 1000)
    assert len(transfers) == 1
    assert transfers[0].amount_atoms == 5_000_000
    assert transfers[0].confirmations == 11


@respx.mock
def test_tron_ignores_other_token_contracts():
    # A look-alike token sent to an invoice address is not your money.
    respx.get(f"{TG}/wallet/getnowblock").mock(
        return_value=httpx.Response(
            200, json={"block_header": {"raw_data": {"number": 1000}}}
        )
    )
    respx.get(f"{TG}/v1/accounts/TUEZSdKsoDHQMeZwihtdoBiN46zxhGWYdH/transactions/trc20").mock(
        return_value=httpx.Response(
            200,
            json={
                "data": [
                    {
                        "transaction_id": "tx1",
                        "block": 990,
                        "from": "TFrom",
                        "to": "TUEZSdKsoDHQMeZwihtdoBiN46zxhGWYdH",
                        "type": "Transfer",
                        "value": "5000000",
                        "token_info": {"address": "TFakeTokenContract", "decimals": 6},
                    }
                ],
                "meta": {},
            },
        )
    )
    adapter = TronAdapter(TRON, TG)
    assert adapter.fetch_transfers(["TUEZSdKsoDHQMeZwihtdoBiN46zxhGWYdH"], 0, 1000) == []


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
