"""L1: the same code against a real EVM, with control a public chain cannot give.

Every other test in this repo either mocks the chain or reads one read-only. This
one deploys a real contract, sends real transfers, and — the point of the whole
exercise — **reverts a block that was already credited**, which is the only way
to prove ``rollback_orphans`` works against a chain rather than against a dict of
hashes a test made up.

Skipped unless a devnet is reachable:

    ./tests/devnet/up.sh
    PAYMENTS_DEVNET_RPC=http://127.0.0.1:8545 \\
        .venv/bin/python -m pytest tests/test_devnet.py -q

Two details keep this deterministic on a chain that is shared and append-only:

* **Every test gets its own derivation index**, so no two tests ever watch the
  same address. Reusing index 0 was how an earlier test's transfer showed up in a
  later test's confirmation window and made an invoice read as overpaid. The base
  is randomised per process, because the devnet survives between runs: a fixed
  base means run 2 hands out the addresses run 1 already paid.
* **The first watcher pass happens before the payment**, as it does in production:
  it writes a chain cursor, and later passes re-scan from there. Skipping it puts
  the payment outside the initial "look back one confirmation window".

Run one test process per devnet. Two processes share the chain, mine blocks under
each other, and a scan from block 0 can see the other's transfers.
"""

from __future__ import annotations

import itertools
import os
import random

import devnet_support as devnet
import pytest

from payments_core.chains.evm import EvmAdapter
from payments_core.config import CHAINS, get_settings
from payments_core.db import init_schema, make_engine, make_session_factory
from payments_core.invoices import create_invoice, seed_pool
from payments_core.models import Invoice, PaymentEvent
from payments_core.watcher import Watcher

DEVNET_RPC = os.environ.get("PAYMENTS_DEVNET_RPC", "")

pytestmark = [
    pytest.mark.devnet,
    pytest.mark.skipif(
        not DEVNET_RPC,
        reason="set PAYMENTS_DEVNET_RPC (e.g. http://127.0.0.1:8545) to run devnet tests",
    ),
]

# m/44'/60'/0' of the BIP39 test mnemonic; index 0 is a published vector.
TEST_EVM_XPUB = (
    "xpub6DCoCpSuQZB2jawqnGMEPS63ePKWkwWPH4TU45Q7LPXWuNd8TMtVxRrgjtEshuqpK3mdhaWHPF"
    "sBngh5GFZaM6si3yZdUsT8ddYM3PwnATt"
)
INVOICE_ADDRESS_0 = "0x9858EfFD232B4033E47d90003D41EC34EcaEda94"

# Handed out to every test that needs an address no other test will watch.
#
# The base is randomised per process because the devnet is append-only and
# survives between runs: a fixed base means run 2 hands out the same addresses as
# run 1, whose transfers are still on chain, and an adapter scan from block 0 then
# sees more than the test created. That produced a one-in-six flake that looked
# like a chain fault.
# Not a secret: any value that differs between runs will do, so a fixed
# pseudo-random base is exactly right here.
_BASE = random.randrange(1_000_000, 900_000_000)  # noqa: S311
_indices = itertools.count(_BASE)


def _next_index() -> int:
    return next(_indices)


def _scratch_address() -> str:
    """A valid 20-byte address nothing else in this suite uses, in any run."""
    return "0x" + f"{next(_indices):040x}"


# -- fixtures --------------------------------------------------------------


@pytest.fixture(scope="module")
def net():
    devnet_instance = devnet.connect(DEVNET_RPC)
    yield devnet_instance
    devnet_instance.close()


@pytest.fixture(scope="module")
def token18(net):
    """The BEP20 shape: 18 decimals, like BSC's USDT."""
    token = net.deploy_token(18)
    assert net.decimals(token) == 18
    return token


@pytest.fixture(scope="module")
def token6(net):
    """The everywhere-else shape: 6 decimals, like USDT on Tron/Polygon."""
    token = net.deploy_token(6)
    assert net.decimals(token) == 6
    return token


@pytest.fixture()
def settings(tmp_path, token18, token6):
    return get_settings(
        db_url=f"sqlite:///{tmp_path / 'devnet.db'}",
        evm_xpub_bsc=TEST_EVM_XPUB,
        evm_xpub_polygon=TEST_EVM_XPUB,
        rpc_bsc=DEVNET_RPC,
        rpc_polygon=DEVNET_RPC,
        contract_bsc=token18.address,
        contract_polygon=token6.address,
    )


@pytest.fixture()
def engine(settings):
    engine = make_engine(settings.db_url)
    init_schema(engine)
    yield engine
    engine.dispose()


@pytest.fixture()
def sessions(engine):
    return make_session_factory(engine)


@pytest.fixture()
def adapter(settings):
    """The BSC shape: 18 decimals, 25 confirmations."""
    adapter = EvmAdapter(settings.spec_for("bsc"), DEVNET_RPC)
    yield adapter
    adapter.close()


@pytest.fixture()
def adapter6(settings):
    """The Polygon shape: 6 decimals, 64 confirmations."""
    adapter = EvmAdapter(settings.spec_for("polygon"), DEVNET_RPC)
    yield adapter
    adapter.close()


# -- helpers ---------------------------------------------------------------


def _poll(settings, chain: str) -> dict[str, int]:
    watcher = Watcher(settings)
    try:
        return watcher.poll_chain(chain)
    finally:
        watcher.close()


def _prime(settings, chain: str) -> None:
    """A pass before any payment, so a chain cursor exists (as in production)."""
    _poll(settings, chain)


def _confirmations(chain: str) -> int:
    return CHAINS[chain].confirmations


def _fund(net, token, to: str, atoms: int) -> dict:
    """Mint to a throwaway account and send, so the transfer has a real sender."""
    payer = net.accounts()[1]
    net.mint(token, payer, atoms)
    return net.transfer(token, payer, to, atoms)


def _invoice(sessions, settings, chain: str, amount: str, *, index: int | None = None) -> Invoice:
    """Create an invoice bound to a derivation index no other test uses."""
    index = _next_index() if index is None else index
    with sessions() as session:
        seed_pool(session, settings, chain, start_index=index, count=1)
        session.commit()
        invoice = create_invoice(
            session, settings, bot_id="devnet", user_id="u1", chain=chain, amount=amount
        )
        session.commit()
        assert invoice.derivation_index == index
        session.expunge(invoice)
        return invoice


# -- the harness itself ----------------------------------------------------


def test_the_artifact_matches_the_chain(net, token18, token6):
    """A stale compiled artifact would make every other test lie."""
    assert net.decimals(token18) == 18
    assert net.decimals(token6) == 6
    # Same bytecode, different constructor argument: the BSC trap in one line.
    assert token18.address != token6.address


def test_the_devnet_is_not_mainnet(net):
    # A test that reverts blocks must never be pointed at a real chain.
    assert net.chain_id() == 31337


def test_the_payment_core_reads_the_same_decimals_the_chain_reports(net, token18, token6):
    assert net.decimals(token18) == CHAINS["bsc"].decimals
    assert net.decimals(token6) == CHAINS["polygon"].decimals


def test_derivation_still_matches_the_published_vector(sessions, settings):
    """The devnet changes nothing about derivation; assert the vector anyway."""
    invoice = _invoice(sessions, settings, "bsc", "1", index=0)
    assert invoice.address == INVOICE_ADDRESS_0


# -- the adapter against a real contract -----------------------------------


def test_adapter_reads_a_real_transfer_from_a_real_contract(net, token6, adapter6):
    """Not a fixture: a deployed contract, a mined transaction, a real log."""
    recipient = _scratch_address()
    _fund(net, token6, recipient, 5_000_000)

    transfers = adapter6.fetch_transfers([recipient], 0, net.block_number())

    assert len(transfers) == 1, "the adapter saw the wrong number of transfers"
    transfer = transfers[0]
    assert transfer.amount_atoms == 5_000_000
    assert transfer.to_address.lower() == recipient.lower()
    assert transfer.block_number > 0
    assert transfer.block_hash.startswith("0x")
    assert transfer.tx_id.startswith("0x")


def test_adapter_reports_18_decimal_atoms_on_the_bsc_shape(net, token18, adapter):
    """1 USDT at 18 decimals is 1e18 atoms, not 1e6.

    Same bytecode as the 6-decimal deployment; only the constructor argument
    differs. Getting this wrong misprices every BSC invoice by 12 orders of
    magnitude, and a unit test that asserts atoms directly cannot see it.
    """
    recipient = _scratch_address()
    _fund(net, token18, recipient, 10**18)

    transfers = adapter.fetch_transfers([recipient], 0, net.block_number())

    assert [t.amount_atoms for t in transfers] == [10**18]


def test_adapter_ignores_a_lookalike_token(net, adapter):
    """Anyone can deploy a contract called USDT. Only the registry contract counts."""
    lookalike = net.deploy_token(18)  # identical name, symbol and decimals
    recipient = _scratch_address()
    _fund(net, lookalike, recipient, 10**18)

    transfers = adapter.fetch_transfers([recipient], 0, net.block_number())

    assert transfers == []


def test_adapter_filters_by_recipient(net, token18, adapter):
    wanted = _scratch_address()
    other = _scratch_address()
    _fund(net, token18, wanted, 3 * 10**18)
    _fund(net, token18, other, 4 * 10**18)

    transfers = adapter.fetch_transfers([wanted], 0, net.block_number())

    assert {t.to_address.lower() for t in transfers} == {wanted.lower()}
    assert sum(t.amount_atoms for t in transfers) == 3 * 10**18


# -- the invoice pipeline --------------------------------------------------


def test_invoice_settles_against_a_real_chain(net, settings, sessions, token18):
    invoice = _invoice(sessions, settings, "bsc", "12.5")

    _prime(settings, "bsc")
    _fund(net, token18, invoice.address, 125 * 10**17)  # exactly 12.5 USDT
    net.mine(_confirmations("bsc") - 1)
    counters = _poll(settings, "bsc")

    assert counters["transfers"] == 1
    assert counters["settled"] == 1

    with sessions() as session:
        settled = session.get(Invoice, invoice.id)
        assert settled is not None
        assert settled.status == "paid"
        assert settled.received_atoms == 125 * 10**17
        assert settled.credited_atoms == 125 * 10**17
        events = session.query(PaymentEvent).filter_by(invoice_id=invoice.id).all()
        assert len(events) == 1
        assert events[0].state == "confirmed"
        assert events[0].confirmations >= _confirmations("bsc")


def test_a_payment_below_the_confirmation_window_credits_nothing(net, settings, sessions, token18):
    """The case that shipped broken: seen early, so it must be promoted later.

    A watcher polling every 15s sees a BSC payment ~75 seconds before it is
    confirmed. If the promotion path is broken the invoice sits at ``pending``
    forever with the money on chain — and nothing raises.
    """
    invoice = _invoice(sessions, settings, "bsc", "5")
    _prime(settings, "bsc")

    _fund(net, token18, invoice.address, 5 * 10**18)
    _poll(settings, "bsc")

    with sessions() as session:
        fresh = session.get(Invoice, invoice.id)
        assert fresh is not None
        assert fresh.status == "pending"
        assert fresh.received_atoms == 5 * 10**18
        assert fresh.credited_atoms == 0
        events = session.query(PaymentEvent).filter_by(invoice_id=invoice.id).all()
        assert [e.state for e in events] == ["detected"]

    # No new transfer: the same one simply gains confirmations.
    net.mine(_confirmations("bsc"))
    _poll(settings, "bsc")

    with sessions() as session:
        settled = session.get(Invoice, invoice.id)
        assert settled is not None
        assert settled.status == "paid", "a payment seen early never settled"
        assert settled.credited_atoms == 5 * 10**18


def test_a_replay_of_the_same_pass_does_not_credit_twice(net, settings, sessions, token18):
    invoice = _invoice(sessions, settings, "bsc", "5")
    _prime(settings, "bsc")
    _fund(net, token18, invoice.address, 5 * 10**18)
    net.mine(_confirmations("bsc") - 1)
    _poll(settings, "bsc")

    # Three more passes over the same window.
    repeats = [_poll(settings, "bsc") for _ in range(3)]

    assert all(c["settled"] == 0 for c in repeats)
    with sessions() as session:
        events = session.query(PaymentEvent).filter_by(invoice_id=invoice.id).all()
        assert len(events) == 1, "a replayed pass inserted a second event"
        settled = session.get(Invoice, invoice.id)
        assert settled is not None
        assert settled.credited_atoms == 5 * 10**18


# -- the reason this rung exists -------------------------------------------


def test_a_real_reorg_reverses_a_credited_payment(net, settings, sessions, token18):
    """Revert the chain, not a dictionary of hashes.

    snapshot -> pay -> confirm -> assert paid -> revert -> mine the height back
    with *different* content -> the reorg pass must un-credit the payment and
    return the invoice to pending.

    ``test_reorg_rollback_reverses_the_credit`` proves the ledger logic against a
    hand-made hash map. This proves the wiring from a chain that really forgot a
    block to that logic.
    """
    invoice = _invoice(sessions, settings, "bsc", "5")
    _prime(settings, "bsc")

    snapshot = net.snapshot()
    receipt = _fund(net, token18, invoice.address, 5 * 10**18)
    paid_block = int(str(receipt["blockNumber"]), 16)
    paid_hash = net.block_hash(paid_block)
    assert paid_hash

    net.mine(_confirmations("bsc") - 1)
    _poll(settings, "bsc")

    with sessions() as session:
        before = session.get(Invoice, invoice.id)
        assert before is not None
        assert before.status == "paid"

    # The chain forgets the payment, then re-occupies the height.
    assert net.revert(snapshot) is True
    net.mine(40)

    replacement = net.block_hash(paid_block)
    assert replacement is not None, "the height was not re-occupied; not a shallow reorg"
    assert replacement != paid_hash, "the height kept its old hash; nothing to reorg"

    watcher = Watcher(settings)
    try:
        orphaned = watcher.check_reorgs("bsc")
    finally:
        watcher.close()

    assert orphaned == 1

    with sessions() as session:
        after = session.get(Invoice, invoice.id)
        assert after is not None
        assert after.status != "paid", "a reorged payment stayed credited"
        assert after.credited_atoms == 0
        events = session.query(PaymentEvent).filter_by(invoice_id=invoice.id).all()
        assert [e.state for e in events] == ["orphaned"]


def test_a_reorg_pass_leaves_an_untouched_payment_alone(net, settings, sessions, token18):
    """The reorg check must not un-credit a payment whose block still stands."""
    invoice = _invoice(sessions, settings, "bsc", "5")
    _prime(settings, "bsc")
    _fund(net, token18, invoice.address, 5 * 10**18)
    net.mine(_confirmations("bsc") - 1)
    _poll(settings, "bsc")

    watcher = Watcher(settings)
    try:
        orphaned = watcher.check_reorgs("bsc")
    finally:
        watcher.close()

    assert orphaned == 0
    with sessions() as session:
        settled = session.get(Invoice, invoice.id)
        assert settled is not None
        assert settled.status == "paid"


# -- 6 decimals, end to end ------------------------------------------------


def test_a_six_decimal_chain_settles_with_its_own_confirmation_window(
    net, settings, sessions, token6
):
    """Polygon shape: 6 decimals and 64 confirmations, on a real chain."""
    invoice = _invoice(sessions, settings, "polygon", "3.25")
    _prime(settings, "polygon")
    _fund(net, token6, invoice.address, 3_250_000)

    # 63 blocks is one short of the Polygon window.
    net.mine(_confirmations("polygon") - 2)
    _poll(settings, "polygon")
    with sessions() as session:
        early = session.get(Invoice, invoice.id)
        assert early is not None
        assert early.status == "pending", "credited before 64 confirmations"

    net.mine(1)
    _poll(settings, "polygon")

    with sessions() as session:
        settled = session.get(Invoice, invoice.id)
        assert settled is not None
        assert settled.status == "paid"
        assert settled.credited_atoms == 3_250_000
        assert settled.expected_atoms == 3_250_000


def test_a_partial_payment_then_the_rest_settles(net, settings, sessions, token18):
    """Two transfers, two events, one invoice — on a real chain."""
    invoice = _invoice(sessions, settings, "bsc", "10")
    _prime(settings, "bsc")

    _fund(net, token18, invoice.address, 4 * 10**18)
    net.mine(_confirmations("bsc") - 1)
    _poll(settings, "bsc")

    with sessions() as session:
        partial = session.get(Invoice, invoice.id)
        assert partial is not None
        assert partial.status == "partial"
        assert partial.credited_atoms == 0

    _fund(net, token18, invoice.address, 6 * 10**18)
    net.mine(_confirmations("bsc") - 1)
    _poll(settings, "bsc")

    with sessions() as session:
        settled = session.get(Invoice, invoice.id)
        assert settled is not None
        assert settled.status == "paid"
        assert settled.credited_atoms == 10 * 10**18
        events = session.query(PaymentEvent).filter_by(invoice_id=invoice.id).all()
        assert len(events) == 2
        assert len({e.tx_id for e in events}) == 2


def test_two_transfers_in_one_transaction_are_two_payments(net, settings, sessions, token18):
    """``log_index`` is load-bearing: one tx can carry several transfers.

    A batch payment for two invoices arrives as two Transfer logs in a single
    transaction. If the adapter or the ledger's uniqueness constraint collapsed
    them, one invoice would never settle and the money would look lost.
    """
    first = _invoice(sessions, settings, "bsc", "1")
    second = _invoice(sessions, settings, "bsc", "1")
    assert first.address != second.address
    _prime(settings, "bsc")

    payer = net.accounts()[1]
    net.mint(token18, payer, 2 * 10**18)
    receipt = net.transfer_two(token18, payer, (first.address, 10**18), (second.address, 10**18))
    assert len(receipt["logs"]) == 2, "the fixture did not produce a two-log transaction"

    net.mine(_confirmations("bsc") - 1)
    _poll(settings, "bsc")

    with sessions() as session:
        for invoice in (first, second):
            settled = session.get(Invoice, invoice.id)
            assert settled is not None
            assert settled.status == "paid", f"invoice {invoice.id} did not settle"
            assert settled.credited_atoms == 10**18

        events = (
            session.query(PaymentEvent)
            .filter(PaymentEvent.invoice_id.in_([first.id, second.id]))
            .all()
        )
        assert len(events) == 2
        assert {e.invoice_id for e in events} == {first.id, second.id}
        # Same transaction, different log indexes — that is what keeps them apart.
        assert len({e.tx_id for e in events}) == 1
        assert len({e.log_index for e in events}) == 2
