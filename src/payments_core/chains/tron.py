"""Tron adapter: TronGrid TRC20 transfer history.

Tron's API is not block-range oriented the way ``eth_getLogs`` is, so this
adapter pages an address's TRC20 history and filters by block number and
contract locally. At invoice volume that is a handful of requests per cycle.

Confirmation counting: Tron produces a block roughly every 3 seconds, so
``confirmations = head - block_number + 1``. TronGrid also exposes a
``solidity`` block; ``only_confirmed=true`` filters to it, which is the
equivalent of a finalized block. This adapter deliberately uses the *latest*
view and computes confirmations itself, so a payment is visible while it is
still confirming instead of appearing only after ~1 minute.
"""

from __future__ import annotations

import httpx

from ..config import ChainSpec
from .base import ChainAdapter, ChainError, Transfer

_PAGE_LIMIT = 200
_MAX_PAGES = 10


class TronAdapter(ChainAdapter):
    def __init__(
        self,
        spec: ChainSpec,
        rpc_url: str,
        api_key: str | None = None,
        *,
        timeout: float = 20.0,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        super().__init__(spec, rpc_url, api_key)
        headers = {"accept": "application/json"}
        if api_key:
            headers["TRON-PRO-API-KEY"] = api_key
        self._client = httpx.Client(timeout=timeout, headers=headers, transport=transport)

    def _get(self, path: str, params: dict[str, object] | None = None) -> dict[str, object]:
        try:
            resp = self._client.get(f"{self.rpc_url}{path}", params=params or {})
        except httpx.HTTPError as exc:
            raise ChainError(f"tron: transport failure: {exc}") from exc
        if resp.status_code != 200:
            raise ChainError(f"tron: HTTP {resp.status_code}: {resp.text[:200]}")
        body = resp.json()
        if not isinstance(body, dict):
            raise ChainError("tron: unexpected response shape")
        return body

    def latest_block(self) -> int:
        body = self._get("/wallet/getnowblock")
        header = body.get("block_header") or {}
        raw = header.get("raw_data") or {}
        number = raw.get("number")
        if not isinstance(number, int):
            raise ChainError("tron: could not read head block number")
        return number

    def fetch_transfers(
        self, addresses: list[str], from_block: int, to_block: int
    ) -> list[Transfer]:
        if not addresses:
            return []
        head = self.latest_block()
        wanted = set(addresses)
        contract = self.spec.contract
        out: list[Transfer] = []

        for address in addresses:
            fingerprint: str | None = None
            for _ in range(_MAX_PAGES):
                params: dict[str, object] = {
                    "limit": _PAGE_LIMIT,
                    "only_confirmed": "false",
                    "contract_address": contract,
                }
                if fingerprint:
                    params["fingerprint"] = fingerprint
                body = self._get(f"/v1/accounts/{address}/transactions/trc20", params)
                rows = body.get("data") or []
                if not isinstance(rows, list):
                    break
                stop = False
                for row in rows:
                    block_number = int(row.get("block", 0) or 0)
                    if block_number <= from_block:
                        stop = True
                        continue
                    if block_number > to_block:
                        continue
                    token = row.get("token_info") or {}
                    if str(token.get("address", "")) != contract:
                        continue  # a different token entirely
                    if str(row.get("type", "Transfer")) != "Transfer":
                        continue
                    to_addr = str(row.get("to", ""))
                    if to_addr not in wanted:
                        continue
                    value = int(row.get("value", 0) or 0)
                    if value <= 0:
                        continue
                    out.append(
                        Transfer(
                            chain=self.chain,
                            tx_id=str(row.get("transaction_id", "")),
                            log_index=int(row.get("event_index", 0) or 0),
                            from_address=str(row.get("from", "")),
                            to_address=to_addr,
                            amount_atoms=value,
                            block_number=block_number,
                            block_hash=str(row.get("block_timestamp", "")),
                            confirmations=max(0, head - block_number + 1),
                        )
                    )
                meta = body.get("meta") or {}
                fingerprint = meta.get("fingerprint") if isinstance(meta, dict) else None
                if stop or not fingerprint:
                    break
        return out

    def native_balance(self, address: str) -> int:
        body = self._get(f"/v1/accounts/{address}")
        rows = body.get("data") or []
        if not isinstance(rows, list) or not rows:
            return 0
        return int(rows[0].get("balance", 0) or 0)

    def close(self) -> None:
        self._client.close()


__all__ = ["TronAdapter"]
