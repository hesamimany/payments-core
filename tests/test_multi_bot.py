"""Several bots, one xpub, one database each — the actual deployment shape.

Each bot runs this library in its own process with its own database. That makes
the bots independent in every respect except one: they share a **seed**, and
therefore an address space.

The failure this file exists for, found by running it:

    bot A and bot B, separate databases, same xpub, both at derivation offset 0
    -> both derive index 0 -> both hand out 0x9858…da94
    -> both watchers scan that address
    -> ONE transfer settles an invoice in BOTH databases

Two customers, one payment, two grants of access. Nothing raised, and no test in
the suite could see it because every test used a single bot.

The fix is ``PAYMENTS_DERIVATION_OFFSET``: each bot owns a disjoint slice of the
index space. These tests pin that, and pin the library surface a bot actually
uses (:class:`Payments`).
"""

from __future__ import annotations

import threading

import pytest

from payments_core import Payments, get_settings
from payments_core.chains.base import ChainAdapter, Transfer
from payments_core.config import CHAINS
from payments_core.models import AddressLease

XPUB = (
    "xpub6DCoCpSuQZB2jawqnGMEPS63ePKWkwWPH4TU45Q7LPXWuNd8TMtVxRrgjtEshuqpK3mdhaWHPF"
    "sBngh5GFZaM6si3yZdUsT8ddYM3PwnATt"
)
USDT_18 = 10**18


def _bot(tmp_path, name: str, offset: int, **overrides: object) -> Payments:
    """One bot: its own database file, its own namespace, the shared xpub."""
    settings = get_settings(
        db_url=f"sqlite:///{tmp_path / f'{name}.db'}",
        bot_id=name,
        derivation_offset=offset,
        evm_xpub_bsc=XPUB,
        **overrides,  # type: ignore[arg-type]
    )
    return Payments(settings).init()


# -- the collision, and that the offset prevents it ------------------------


def test_two_bots_with_the_same_namespace_hand_out_the_same_address(tmp_path):
    """The bug, kept as a test so the reason for the offset cannot be lost.

    This is what a naive "one database per bot" deployment does. It is asserted
    rather than prevented because the library cannot see another bot's database —
    so the guard has to be the offset, and this test documents the cost of
    forgetting it.
    """
    a = _bot(tmp_path, "a", offset=0)
    b = _bot(tmp_path, "b", offset=0)
    try:
        first = a.create_invoice(user_id="u1", chain="bsc", amount="10")
        second = b.create_invoice(user_id="u1", chain="bsc", amount="10")
        assert first.address == second.address
        assert first.id != second.id
    finally:
        a.close()
        b.close()


def test_disjoint_namespaces_never_hand_out_the_same_address(tmp_path):
    """The fix: each bot starts at its own index base."""
    bots = {
        "a": _bot(tmp_path, "a", offset=0),
        "b": _bot(tmp_path, "b", offset=100_000),
        "c": _bot(tmp_path, "c", offset=200_000),
    }
    try:
        addresses = {
            name: bots[name].create_invoice(user_id="u1", chain="bsc", amount="10").address
            for name in bots
        }
        assert len(set(addresses.values())) == 3, addresses

        # And the index the bot actually used is in its own slice.
        for name, base in (("a", 0), ("b", 100_000), ("c", 200_000)):
            with bots[name].sessions() as session:
                lease = session.query(AddressLease).one()
                assert base <= lease.derivation_index < base + 100_000
    finally:
        for bot in bots.values():
            bot.close()


def test_an_offset_namespace_keeps_counting_from_its_base(tmp_path):
    bot = _bot(tmp_path, "a", offset=5_000)
    try:
        indices = []
        for _ in range(3):
            view = bot.create_invoice(user_id="u1", chain="bsc", amount="1")
            with bot.sessions() as session:
                lease = (
                    session.query(AddressLease).filter_by(invoice_id=view.id).one()
                )
                indices.append(lease.derivation_index)
        assert indices == [5_000, 5_001, 5_002]
    finally:
        bot.close()


def test_seed_pool_honours_the_namespace(tmp_path):
    bot = _bot(tmp_path, "a", offset=7_000)
    try:
        addresses = bot.seed_pool("bsc", count=3)
        assert len(addresses) == 3
        with bot.sessions() as session:
            indices = sorted(
                lease.derivation_index for lease in session.query(AddressLease).all()
            )
        assert indices == [7_000, 7_001, 7_002]
    finally:
        bot.close()


def test_two_bots_on_one_xpub_do_not_settle_each_other_s_invoices(tmp_path):
    """End to end with a fake chain: one transfer, one bot settles.

    Both bots watch the same xpub, so both are handed the same observed transfer.
    Only the bot whose address it actually is may credit it.
    """
    a = _bot(tmp_path, "a", offset=0)
    b = _bot(tmp_path, "b", offset=100_000)
    try:
        invoice_a = a.create_invoice(user_id="u1", chain="bsc", amount="10")
        invoice_b = b.create_invoice(user_id="u1", chain="bsc", amount="10")
        assert invoice_a.address != invoice_b.address

        transfer = Transfer(
            chain="bsc",
            tx_id="0xfeed",
            log_index=0,
            from_address="0x" + "11" * 20,
            to_address=invoice_a.address,
            amount_atoms=10 * USDT_18,
            block_number=1_000,
            block_hash="0xblock",
            confirmations=100,
        )

        class FakeChain(ChainAdapter):
            def __init__(self) -> None:
                super().__init__(CHAINS["bsc"], "https://fake.invalid")

            def latest_block(self) -> int:
                return 1_000

            def fetch_transfers(
                self, addresses: list[str], from_block: int, to_block: int
            ) -> list[Transfer]:
                # The watcher normalises EVM addresses to lower case before
                # handing them over, so compare case-insensitively.
                wanted = {a.lower() for a in addresses}
                return [transfer] if invoice_a.address.lower() in wanted else []

            def native_balance(self, address: str) -> int:
                return 0

        from payments_core.watcher import Watcher

        for bot in (a, b):
            watcher = Watcher(bot.settings, adapters={"bsc": FakeChain()})
            try:
                watcher.poll_chain("bsc")
            finally:
                watcher.close()

        settled_a = a.view(invoice_a.id)
        untouched_b = b.view(invoice_b.id)
        assert settled_a is not None and settled_a.status == "paid"
        assert untouched_b is not None
        assert untouched_b.status == "pending", (
            "bot B credited a payment that was made to bot A's address"
        )
        assert untouched_b.received_atoms == 0
    finally:
        a.close()
        b.close()


# -- the library surface ---------------------------------------------------


def test_bot_id_is_stamped_from_settings(tmp_path):
    bot = _bot(tmp_path, "shop-bot", offset=0)
    try:
        view = bot.create_invoice(user_id="42", chain="bsc", amount="5")
        with bot.sessions() as session:
            from payments_core.models import Invoice

            invoice = session.get(Invoice, view.id)
            assert invoice is not None
            assert invoice.bot_id == "shop-bot"
    finally:
        bot.close()


def test_the_facade_returns_a_view_a_bot_can_render(tmp_path):
    bot = _bot(tmp_path, "a", offset=0)
    try:
        view = bot.create_invoice(user_id="42", chain="bsc", amount="5.25")
        assert view.status == "pending"
        assert view.expected_human == "5.25"
        assert view.network == "mainnet"
        assert view.address
        assert view.amount_uri.startswith("ethereum:")
        reloaded = bot.view(view.id)
        assert reloaded is not None and reloaded.id == view.id
        assert bot.is_settled(view.id) is False
    finally:
        bot.close()


def test_the_facade_cancels_and_frees_the_address(tmp_path):
    bot = _bot(tmp_path, "a", offset=0)
    try:
        view = bot.create_invoice(user_id="42", chain="bsc", amount="5")
        assert bot.cancel(view.id) is True
        cancelled = bot.view(view.id)
        assert cancelled is not None and cancelled.status == "cancelled"
        with bot.sessions() as session:
            lease = session.query(AddressLease).filter_by(invoice_id=view.id).first()
            assert lease is None
    finally:
        bot.close()


def test_open_invoices_are_scoped_to_the_bot_s_network(tmp_path):
    bot = _bot(tmp_path, "a", offset=0)
    try:
        bot.create_invoice(user_id="1", chain="bsc", amount="1")
        bot.create_invoice(user_id="2", chain="bsc", amount="2")
        assert len(bot.open_invoices()) == 2
        assert len(bot.open_invoices("bsc")) == 2
        assert bot.open_invoices("tron") == []
    finally:
        bot.close()


def test_audit_rows_are_readable_through_the_facade(tmp_path):
    bot = _bot(tmp_path, "a", offset=0)
    try:
        bot.create_invoice(user_id="42", chain="bsc", amount="5")
        rows = bot.audit(limit=10)
        assert any(row["action"] == "invoice.created" for row in rows)
    finally:
        bot.close()


def test_init_is_idempotent(tmp_path):
    bot = _bot(tmp_path, "a", offset=0)
    try:
        bot.init()
        bot.init()
        bot.create_invoice(user_id="42", chain="bsc", amount="5")
    finally:
        bot.close()


def test_init_schema_is_idempotent_and_stamps_a_version(tmp_path):
    from sqlalchemy import text

    from payments_core.db import SCHEMA_VERSION, make_engine

    engine = make_engine(f"sqlite:///{tmp_path / 'v.db'}")
    try:
        from payments_core.db import init_schema

        init_schema(engine)
        init_schema(engine)
        with engine.begin() as conn:
            stamped = conn.execute(text("SELECT version FROM schema_meta WHERE id = 1")).scalar()
        assert stamped == SCHEMA_VERSION
    finally:
        engine.dispose()


def test_an_incompatible_schema_version_fails_loudly(tmp_path):
    """A public library is upgraded in place, by people who hold money rows.

    ``create_all`` only creates missing tables: it will happily run new code
    against an old schema, which is how a ledger silently loses a column. A
    version stamp turns that into a startup failure instead.
    """
    from sqlalchemy import text

    from payments_core.db import SchemaVersionError, init_schema, make_engine

    engine = make_engine(f"sqlite:///{tmp_path / 'old.db'}")
    try:
        init_schema(engine)
        with engine.begin() as conn:
            conn.execute(text("UPDATE schema_meta SET version = 999 WHERE id = 1"))
        with pytest.raises(SchemaVersionError, match="does not match this package"):
            init_schema(engine)
    finally:
        engine.dispose()


def test_context_manager_closes_cleanly(tmp_path):
    settings = get_settings(
        db_url=f"sqlite:///{tmp_path / 'ctx.db'}",
        bot_id="ctx",
        evm_xpub_bsc=XPUB,
    )
    with Payments(settings) as pay:
        pay.create_invoice(user_id="1", chain="bsc", amount="1")


# -- the watcher as a library ---------------------------------------------


class _BlockingAdapter(ChainAdapter):
    """Adapter that blocks until told to stop, so the thread stays alive."""

    def __init__(self) -> None:
        super().__init__(CHAINS["bsc"], "https://fake.invalid")
        self.calls = 0
        self.release = threading.Event()

    def latest_block(self) -> int:
        return 1_000

    def fetch_transfers(
        self, addresses: list[str], from_block: int, to_block: int
    ) -> list[Transfer]:
        self.calls += 1
        self.release.wait(0.5)
        return []

    def native_balance(self, address: str) -> int:
        return 0


def test_start_watcher_runs_in_a_background_thread(tmp_path, monkeypatch):
    """A bot must be able to run the watcher in-process, without signal handlers."""
    bot = _bot(tmp_path, "a", offset=0)
    adapter = _BlockingAdapter()
    monkeypatch.setattr(
        "payments_core.service.Watcher",
        _watcher_factory(bot.settings, adapter),
    )
    # poll_chain returns early when no invoice is open, so give it one.
    bot.create_invoice(user_id="42", chain="bsc", amount="5")
    try:
        assert bot.start_watcher(poll_interval_seconds=1) is True
        assert bot.is_watching is True
        assert bot.start_watcher() is False, "a second loop must not start"

        deadline = threading.Event()
        for _ in range(100):
            if adapter.calls:
                break
            deadline.wait(0.02)
        assert adapter.calls > 0, "the watcher thread never polled"

        adapter.release.set()
        bot.stop_watcher(timeout=5)
        assert bot.is_watching is False
    finally:
        adapter.release.set()
        bot.close()


def test_a_crashing_watcher_does_not_take_the_bot_down(tmp_path, monkeypatch, caplog):
    """A dead watcher must be loud, not silent — silence looks like 'nobody paid'."""
    bot = _bot(tmp_path, "a", offset=0)
    monkeypatch.setattr(
        "payments_core.service.Watcher", _exploding_watcher_factory(bot.settings)
    )
    try:
        with caplog.at_level("ERROR"):
            bot.start_watcher()
            for _ in range(200):
                if not bot.is_watching:
                    break
                threading.Event().wait(0.01)
        assert "watcher thread died" in caplog.text
    finally:
        bot.close()


def test_poll_once_works_without_a_thread(tmp_path, monkeypatch):
    """For a bot that already has a scheduler, or for a cron job."""
    bot = _bot(tmp_path, "a", offset=0)
    monkeypatch.setattr(
        "payments_core.service.Watcher", _watcher_factory(bot.settings, _BlockingAdapter())
    )
    try:
        bot.create_invoice(user_id="42", chain="bsc", amount="5")
        result = bot.poll_once("bsc")
        assert "bsc" in result.chains
        assert result.settled == 0
        assert result.transfers == 0
    finally:
        bot.close()


# -- helpers ---------------------------------------------------------------


def _watcher_factory(settings, adapter):
    from payments_core.watcher import Watcher

    class _Watcher(Watcher):
        def __init__(self, *args: object, **kwargs: object) -> None:
            kwargs["adapters"] = {"bsc": adapter}
            super().__init__(settings, **kwargs)  # type: ignore[arg-type]

    return _Watcher


def _exploding_watcher_factory(settings):
    from payments_core.watcher import Watcher

    class _Watcher(Watcher):
        def __init__(self, *args: object, **kwargs: object) -> None:
            super().__init__(settings)

        def run_forever(self, **kwargs: object) -> None:
            raise RuntimeError("simulated watcher crash")

    return _Watcher


@pytest.mark.parametrize("offset", [0, 1, 100_000])
def test_namespace_description_is_stable(offset):
    settings = get_settings(derivation_offset=offset)
    description = settings.address_namespace()
    assert str(offset) in description or offset == 0
    if offset == 0:
        assert "default namespace" in description
