"""A local EVM devnet, driven over plain JSON-RPC.

Why this exists: three things the payment core must survive cannot be tested
against a public chain.

* **A real reorg.** ``evm_snapshot`` / ``evm_revert`` removes a credited block and
  lets the height be re-occupied by different content — the shallow reorg that
  ``rollback_orphans`` exists for. You cannot order one on BSC.
* **An exact amount.** Public testnet faucets hand out round numbers; an invoice
  needs 12.345678 and a deliberate underpayment needs 12.30.
* **Both decimal widths from one bytecode.** The same contract deployed at 6 and
  at 18 decimals, so the BSC footgun is exercised with real transfers.

No web3, no eth-account: anvil runs with unlocked accounts, so transactions are
sent with ``eth_sendTransaction`` and never signed here. Calldata is encoded by
hand, which is only viable because every argument in the mock token is a
fixed-width word.

Requires an anvil instance:

    docker run -d --name anvil-dev -p 8545:8545 \\
        ghcr.io/foundry-rs/foundry:latest \\
        "anvil --host 0.0.0.0 --port 8545 --chain-id 31337"
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass
from pathlib import Path

import httpx
from Crypto.Hash import keccak

ARTIFACT = Path(__file__).resolve().parent / "devnet" / "MockUSDT.json"

TRANSFER_TOPIC = "0xddf252ad1be2c89b69c2b068fc378daa952ba7f163c4a11628f55a4df523b3ef"


class DevnetError(RuntimeError):
    pass


def selector(signature: str) -> str:
    """4-byte function selector, e.g. ``transfer(address,uint256)``."""
    digest = keccak.new(digest_bits=256)
    digest.update(signature.encode())
    return "0x" + digest.hexdigest()[:8]


def word(value: int) -> str:
    if value < 0:
        raise DevnetError("cannot encode a negative word")
    return f"{value:064x}"


def address_word(address: str) -> str:
    return word(int(address.lower().removeprefix("0x"), 16))


def load_artifact() -> dict:
    if not ARTIFACT.exists():
        raise DevnetError(
            f"{ARTIFACT} is missing; run tests/devnet/build_mock_token.py "
            "(it needs a solc 0.8.24 binary)"
        )
    return json.loads(ARTIFACT.read_text())


@dataclass(frozen=True, slots=True)
class Token:
    address: str
    decimals: int


# Methods that change chain state. A transport failure mid-call is ambiguous for
# these — the transaction may or may not have been mined — so they are never
# retried silently.
_MUTATING = frozenset(
    {"eth_sendTransaction", "eth_sendRawTransaction", "evm_mine", "evm_revert", "evm_snapshot"}
)


class Devnet:
    """Thin JSON-RPC client plus the handful of token helpers a test needs."""

    def __init__(self, rpc_url: str, *, timeout: float = 30.0) -> None:
        self.rpc_url = rpc_url
        # Anvil closes idle keep-alive sockets. Reusing one from httpx's pool then
        # fails with "server disconnected without sending a response", which looks
        # like a chain fault and makes the whole suite flaky for no real reason.
        # A local devnet is cheap to reconnect to, so do not pool at all.
        self._client = httpx.Client(
            timeout=timeout,
            limits=httpx.Limits(max_keepalive_connections=0, max_connections=16),
        )
        self._rpc_id = 0

    # -- transport ---------------------------------------------------------
    def rpc(self, method: str, params: list[object] | None = None) -> object:
        self._rpc_id += 1
        payload = {"jsonrpc": "2.0", "id": self._rpc_id, "method": method, "params": params or []}

        # Retry policy:
        #   * a read is always safe to retry;
        #   * a connect-time failure never reached the node, so it is safe too;
        #   * a mutating call that was *sent* and then lost is ambiguous — the
        #     transaction may have been mined — so it is never retried.
        last: Exception | None = None
        for attempt in range(2):
            try:
                resp = self._client.post(self.rpc_url, json=payload)
            except httpx.TransportError as err:
                last = err
                retryable = isinstance(err, httpx.ConnectError) or method not in _MUTATING
                if attempt == 0 and retryable:
                    time.sleep(0.1)
                    continue
                raise DevnetError(
                    f"{method}: devnet did not answer ({type(err).__name__}). "
                    "Is the anvil container still running? ./tests/devnet/up.sh"
                ) from err

            if resp.status_code != 200:
                raise DevnetError(f"{method}: HTTP {resp.status_code}: {resp.text[:200]}")
            body = resp.json()
            if "error" in body:
                raise DevnetError(f"{method}: {body['error']}")
            return body.get("result")

        raise DevnetError(f"{method}: {last}")  # pragma: no cover - loop returns or raises

    def close(self) -> None:
        self._client.close()

    # -- chain -------------------------------------------------------------
    def chain_id(self) -> int:
        return int(str(self.rpc("eth_chainId")), 16)

    def block_number(self) -> int:
        return int(str(self.rpc("eth_blockNumber")), 16)

    def accounts(self) -> list[str]:
        result = self.rpc("eth_accounts")
        if not isinstance(result, list):
            raise DevnetError(f"eth_accounts returned {result!r}")
        return [str(a) for a in result]

    def block_hash(self, number: int) -> str | None:
        block = self.rpc("eth_getBlockByNumber", [hex(number), False])
        return None if not isinstance(block, dict) else str(block.get("hash"))

    def mine(self, blocks: int = 1) -> None:
        for _ in range(blocks):
            self.rpc("evm_mine", [])

    def snapshot(self) -> str:
        return str(self.rpc("evm_snapshot"))

    def revert(self, snapshot_id: str) -> bool:
        return bool(self.rpc("evm_revert", [snapshot_id]))

    def wait_receipt(self, tx_hash: str, *, timeout: float = 20.0) -> dict:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            receipt = self.rpc("eth_getTransactionReceipt", [tx_hash])
            if isinstance(receipt, dict):
                if int(str(receipt.get("status", "0x1")), 16) != 1:
                    raise DevnetError(f"transaction {tx_hash} reverted")
                return receipt
            time.sleep(0.05)
        raise DevnetError(f"no receipt for {tx_hash} within {timeout}s")

    # -- transactions ------------------------------------------------------
    def send(self, *, sender: str, to: str | None, data: str) -> dict:
        tx: dict[str, object] = {"from": sender, "data": data, "gas": hex(3_000_000)}
        if to is not None:
            tx["to"] = to
        return self.wait_receipt(str(self.rpc("eth_sendTransaction", [tx])))

    def call(self, *, to: str, data: str) -> str:
        result = self.rpc("eth_call", [{"to": to, "data": data}, "latest"])
        if not isinstance(result, str):
            raise DevnetError(f"eth_call returned {result!r}")
        return result

    # -- token -------------------------------------------------------------
    def deploy_token(self, decimals: int, *, sender: str | None = None) -> Token:
        artifact = load_artifact()
        sender = sender or self.accounts()[0]
        # Constructor takes a single uint8, so the deploy data is bytecode plus
        # one 32-byte word. No ABI encoder needed.
        data = artifact["bytecode"] + word(decimals)
        receipt = self.send(sender=sender, to=None, data=data)
        address = receipt.get("contractAddress")
        if not address:
            raise DevnetError("deployment produced no contractAddress")
        return Token(address=str(address), decimals=decimals)

    def decimals(self, token: Token) -> int:
        return int(self.call(to=token.address, data=selector("decimals()")), 16)

    def balance_of(self, token: Token, address: str) -> int:
        data = selector("balanceOf(address)") + address_word(address)
        return int(self.call(to=token.address, data=data), 16)

    def mint(self, token: Token, to: str, atoms: int, *, sender: str | None = None) -> dict:
        data = selector("mint(address,uint256)") + address_word(to) + word(atoms)
        return self.send(sender=sender or self.accounts()[0], to=token.address, data=data)

    def transfer(self, token: Token, sender: str, to: str, atoms: int) -> dict:
        data = selector("transfer(address,uint256)") + address_word(to) + word(atoms)
        return self.send(sender=sender, to=token.address, data=data)

    def transfer_two(
        self,
        token: Token,
        sender: str,
        first: tuple[str, int],
        second: tuple[str, int],
    ) -> dict:
        """Two transfers in one transaction — two Transfer logs, one tx hash."""
        data = (
            selector("transferTwo(address,uint256,address,uint256)")
            + address_word(first[0])
            + word(first[1])
            + address_word(second[0])
            + word(second[1])
        )
        return self.send(sender=sender, to=token.address, data=data)


def connect(rpc_url: str) -> Devnet:
    """Connect and fail with an actionable message rather than a stack trace."""
    devnet = Devnet(rpc_url)
    try:
        devnet.chain_id()
    except Exception as exc:
        devnet.close()
        raise DevnetError(
            f"no devnet at {rpc_url} ({exc}). Start one with:\n"
            "  docker run -d --name anvil-dev -p 8545:8545 \\\n"
            "      ghcr.io/foundry-rs/foundry:latest \\\n"
            '      "anvil --host 0.0.0.0 --port 8545 --chain-id 31337"'
        ) from exc
    return devnet


__all__ = [
    "ARTIFACT",
    "TRANSFER_TOPIC",
    "Devnet",
    "DevnetError",
    "Token",
    "address_word",
    "connect",
    "load_artifact",
    "selector",
    "word",
]
