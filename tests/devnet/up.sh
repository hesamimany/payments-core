#!/usr/bin/env bash
# Start (or restart) the local anvil devnet used by tests/test_devnet.py.
#
#   ./tests/devnet/up.sh          # start on 8545
#   ./tests/devnet/up.sh 9545     # start on another port
#   ./tests/devnet/up.sh --stop   # stop it
#
# Anvil runs with unlocked accounts, so the tests send transactions with
# eth_sendTransaction and never sign anything. That is why this devnet must only
# ever be used for tests: anyone who can reach the port can move its funds, and
# the mock token has an open mint.
set -euo pipefail

CONTAINER=anvil-dev
PORT="${1:-8545}"

if [ "${1:-}" = "--stop" ]; then
    docker rm -f "$CONTAINER" >/dev/null 2>&1 || true
    echo "stopped $CONTAINER"
    exit 0
fi

docker rm -f "$CONTAINER" >/dev/null 2>&1 || true
docker run -d --name "$CONTAINER" -p "${PORT}:8545" \
    ghcr.io/foundry-rs/foundry:latest \
    "anvil --host 0.0.0.0 --port 8545 --chain-id 31337" >/dev/null

for _ in $(seq 1 40); do
    if curl -s -m 2 -X POST "http://127.0.0.1:${PORT}" \
        -H 'content-type: application/json' \
        -d '{"jsonrpc":"2.0","id":1,"method":"eth_chainId","params":[]}' >/dev/null; then
        echo "devnet up on http://127.0.0.1:${PORT} (chain id 31337)"
        echo
        echo "PAYMENTS_DEVNET_RPC=http://127.0.0.1:${PORT} .venv/bin/python -m pytest tests/test_devnet.py -q"
        exit 0
    fi
    sleep 0.5
done

echo "anvil did not come up; check 'docker logs $CONTAINER'" >&2
exit 1
