#!/usr/bin/env python
"""Compile ``MockUSDT.sol`` into the artifact the devnet tests deploy.

Run this after editing the contract; the generated JSON is committed so the test
suite never needs a Solidity compiler (or a working package mirror) to run.

    # any solc 0.8.24 binary works, e.g.
    curl -o solc https://binaries.soliditylang.org/linux-amd64/solc-linux-amd64-v0.8.24+commit.e11b9ed9
    chmod +x solc && SOLC=./solc .venv/bin/python tests/devnet/build_mock_token.py

Verifying the artifact is cheap and worth doing once after any change:
``tests/test_devnet.py`` asserts that the deployed contract reports the
decimals it was constructed with, and that a real ``Transfer`` log reaches the
adapter — so a stale artifact fails the suite rather than passing silently.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
SOURCE = HERE / "MockUSDT.sol"
ARTIFACT = HERE / "MockUSDT.json"


def main() -> int:
    solc = os.environ.get("SOLC") or "solc"
    result = subprocess.run(
        [solc, "--combined-json", "abi,bin", "--optimize", "--optimize-runs", "200", str(SOURCE)],
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        print(result.stderr or result.stdout, file=sys.stderr)
        return result.returncode

    combined = json.loads(result.stdout)
    key = next(k for k in combined["contracts"] if k.endswith(":MockUSDT"))
    contract = combined["contracts"][key]
    # solc emits ``abi`` as a JSON string in some builds and as a list in
    # others; accept either rather than pinning a compiler minor version.
    abi = contract["abi"]
    if isinstance(abi, str):
        abi = json.loads(abi)
    artifact = {
        "contract": "MockUSDT",
        "compiler": combined.get("version"),
        "abi": abi,
        "bytecode": "0x" + contract["bin"],
    }
    ARTIFACT.write_text(json.dumps(artifact, indent=2) + "\n")
    print(f"wrote {ARTIFACT} ({len(artifact['bytecode']) // 2 - 1} bytes of bytecode)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
