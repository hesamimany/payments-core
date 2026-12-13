"""EVM adapter: JSON-RPC ``eth_getLogs`` against the canonical USDT contract.

Only ``Transfer`` events where ``topic2 == the invoice address`` are returned,
which keeps the result set proportional to your own invoices rather than to
global USDT traffic.
"""

from __future__ import annotations

import httpx

from ..config import ChainSpec
from .base import ChainAdapter, ChainError, Transfer

# keccak256("Transfer(address,address,uint256)")
TRANSFER_TOPIC = "0xddf252ad1be2c89b69c2b068fc378daa952ba7f163c4a11628f55a4df523b3ef"


def _pad_address(address: str) -> str:
    return "0x" + "0" * 24 + address.lower().removeprefix("0x")


def _hex_to_int(value: str) -> int:
    if not value or value == "0x":
        return 0
    return int(value, 16)


class EvmAdapter(ChainAdapter):
    def __init__(
        self,
        spec: ChainSpec,
        rpc_url: str,
        api_key: str | None = None,
        *,
        timeout: float = 20.0,
        max_block_range: int = 1000,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        super().__init__(spec, rpc_url, api_key)
        self._client = httpx.Client(
            timeout=timeout,
            headers={"content-type": "application/json"},
            transport=transport,
        )
        self._max_block_range = max_block_range
        self._rpc_id = 0

    # -- transport ---------------------------------------------------------
    def _rpc(self, method: str, params: list[object]) -> object:
        self._rpc_id += 1
        payload = {"jsonrpc": "2.0", "id": self._rpc_id, "method": method, "params": params}
        try:
            resp = self._client.post(self.rpc_url, json=payload)
        except httpx.HTTPError as exc:
            raise ChainError(f"{self.chain}: RPC transport failure: {exc}") from exc
        if resp.status_code != 200:
            raise ChainError(f"{self.chain}: RPC HTTP {resp.status_code}: {resp.text[:200]}")
        body = resp.json()
        if "error" in body:
            raise ChainError(f"{self.chain}: RPC error: {body['error']}")
        return body.get("result")

    # -- ChainAdapter ------------------------------------------------------
    def latest_block(self) -> int:
        return _hex_to_int(str(self._rpc("eth_blockNumber", [])))

    def block_hash(self, block_number: int) -> str:
        result = self._rpc("eth_getBlockByNumber", [hex(block_number), False])
        if not isinstance(result, dict):
            raise ChainError(f"{self.chain}: block {block_number} unavailable")
        return str(result.get("hash", ""))

    def fetch_transfers(
        self, addresses: list[str], from_block: int, to_block: int
    ) -> list[Transfer]:
        if not addresses:
            return []
        if to_block < from_block:
            return []

        head = self.latest_block()
        wanted = {a.lower() for a in addresses}
        out: list[Transfer] = []

        cursor = from_block
        while cursor < to_block:
            chunk_end = min(cursor + self._max_block_range, to_block)
            logs = self._rpc(
                "eth_getLogs",
                [
                    {
                        "address": self.spec.contract,
                        "fromBlock": hex(cursor + 1),
                        "toBlock": hex(chunk_end),
                        "topics": [TRANSFER_TOPIC, None, [_pad_address(a) for a in addresses]],
                    }
                ],
            )
            if not isinstance(logs, list):
                raise ChainError(f"{self.chain}: unexpected eth_getLogs payload")

            for entry in logs:
                topics = entry.get("topics") or []
                if len(topics) < 3:
                    continue
                to_addr = "0x" + str(topics[2])[-40:]
                if to_addr.lower() not in wanted:
                    continue
                amount = _hex_to_int(str(entry.get("data", "0x0")))
                if amount <= 0:
                    continue
                block_number = _hex_to_int(str(entry.get("blockNumber", "0x0")))
                out.append(
                    Transfer(
                        chain=self.chain,
                        tx_id=str(entry.get("transactionHash", "")),
                        log_index=_hex_to_int(str(entry.get("logIndex", "0x0"))),
                        from_address="0x" + str(topics[1])[-40:],
                        to_address=to_addr,
                        amount_atoms=amount,
                        block_number=block_number,
                        block_hash=str(entry.get("blockHash", "")),
                        confirmations=max(0, head - block_number + 1),
                    )
                )
            cursor = chunk_end
        return out

    def native_balance(self, address: str) -> int:
        return _hex_to_int(str(self._rpc("eth_getBalance", [address, "latest"])))

    def close(self) -> None:
        self._client.close()

    @property
    def supports_reorg_check(self) -> bool:
        return True


__all__ = ["TRANSFER_TOPIC", "EvmAdapter"]
