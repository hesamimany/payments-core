"""The per-bot library surface.

One bot = one database = one :class:`Payments` instance. This module exists so a
bot author never has to wire an engine, a session factory, the ledger and the
watcher loop together by hand:

    from payments_core import Payments, get_settings

    pay = Payments(get_settings())          # its own DB, its own bot_id
    pay.init()                              # create schema (idempotent)
    pay.start_watcher()                     # background thread, daemon

    view = pay.create_invoice(user_id="42", chain="tron", amount="5.00")
    ...                                     # show view.address to the user
    if pay.view(view.id).status == "paid":  # or poll, or react to a callback

    pay.close()

Everything money-shaped stays inside the package: derivation, confirmation
counting, reorg rollback, exactly-once crediting, and the dust/tolerance rules.

Two things this module is deliberately strict about:

* **Address namespaces.** Each bot has its own database, so each bot's lease table
  starts empty, so each bot derives index 0 — the same address on a shared xpub.
  ``PAYMENTS_DERIVATION_OFFSET`` partitions that space; :meth:`Payments.init`
  logs the namespace it is using so a misconfiguration is visible at startup.
* **One watcher per database.** Two threads polling the same DB duplicate work and
  race on the cursor. :meth:`start_watcher` is idempotent and refuses to start a
  second loop.
"""

from __future__ import annotations

import logging
import threading
from dataclasses import dataclass
from typing import Any

from sqlalchemy.orm import Session

from .config import Settings, get_settings
from .db import init_schema, make_engine, make_session_factory, write_transaction
from .invoices import (
    InvoiceView,
    cancel_invoice,
    create_invoice,
    get_invoice,
    list_open_invoices,
    seed_pool,
    to_view,
)
from .models import AuditLog, InvoiceStatus
from .watcher import Watcher

log = logging.getLogger(__name__)

SETTLED_STATUSES = frozenset({InvoiceStatus.PAID.value, InvoiceStatus.OVERPAID.value})


@dataclass(frozen=True, slots=True)
class PollResult:
    """What one polling pass did, per chain."""

    chains: dict[str, dict[str, int]]

    @property
    def settled(self) -> int:
        return sum(c.get("settled", 0) for c in self.chains.values())

    @property
    def transfers(self) -> int:
        return sum(c.get("transfers", 0) for c in self.chains.values())


class Payments:
    """A single bot's view of payments-core.

    Not thread-safe for concurrent writes from several threads *and* a watcher
    loop at once — that is what the database transaction is for, and SQLite runs
    in WAL mode with ``BEGIN IMMEDIATE``. Bot handlers should do their DB work
    off the event loop (``asyncio.to_thread``) rather than sharing a session.
    """

    def __init__(self, settings: Settings | None = None) -> None:
        self.settings = settings or get_settings()
        self.engine = make_engine(self.settings.db_url)
        self.sessions = make_session_factory(self.engine)
        self._watcher: Watcher | None = None
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()

    # -- lifecycle ---------------------------------------------------------
    def init(self) -> Payments:
        """Create the schema. Safe to call on every start."""
        init_schema(self.engine)
        log.info(
            "payments ready: bot=%s db=%s network=%s namespace=%s",
            self.settings.bot_id,
            self.settings.db_url,
            self.settings.network,
            self.settings.address_namespace(),
        )
        return self

    def close(self) -> None:
        self.stop_watcher()
        self.engine.dispose()

    def __enter__(self) -> Payments:
        return self.init()

    def __exit__(self, *exc_info: object) -> None:
        self.close()

    # -- invoices ----------------------------------------------------------
    def create_invoice(
        self,
        *,
        user_id: str,
        chain: str,
        amount: str | int,
        reference: str | None = None,
        metadata: dict[str, Any] | None = None,
        ttl_seconds: int | None = None,
    ) -> InvoiceView:
        """Create an invoice for this bot and return the view a bot should show.

        ``bot_id`` comes from settings, so a bot never has to pass it — and can
        never pass a different one by accident.
        """
        with self.sessions() as session:
            invoice = create_invoice(
                session,
                self.settings,
                bot_id=self.settings.bot_id,
                user_id=user_id,
                chain=chain,
                amount=amount,
                reference=reference,
                metadata=metadata,
                ttl_seconds=ttl_seconds,
            )
            return to_view(session, invoice)

    def view(self, invoice_id: str) -> InvoiceView | None:
        with self.sessions() as session:
            invoice = get_invoice(session, invoice_id)
            return None if invoice is None else to_view(session, invoice)

    def is_settled(self, invoice_id: str) -> bool:
        view = self.view(invoice_id)
        return view is not None and view.status in SETTLED_STATUSES

    def cancel(self, invoice_id: str, *, actor: str = "bot") -> bool:
        with self.sessions() as session:
            return cancel_invoice(session, invoice_id, actor=actor)

    def open_invoices(self, chain: str | None = None) -> list[InvoiceView]:
        with self.sessions() as session:
            return [
                to_view(session, invoice)
                for invoice in list_open_invoices(
                    session, chain, network=self.settings.network
                )
            ]

    def audit(self, limit: int = 50) -> list[dict[str, Any]]:
        """Recent audit rows, newest first. Append-only, so this is the ledger's story."""
        with self.sessions() as session:
            rows = (
                session.query(AuditLog)
                .order_by(AuditLog.id.desc())
                .limit(limit)
                .all()
            )
            return [
                {
                    "at": row.at.isoformat(),
                    "actor": row.actor,
                    "action": row.action,
                    "invoice_id": row.invoice_id,
                    "detail": row.detail,
                }
                for row in rows
            ]

    # -- address pool ------------------------------------------------------
    def seed_pool(
        self, chain: str, *, count: int = 10, start_index: int | None = None
    ) -> list[str]:
        """Pre-derive addresses. Required for Tron, where an address must be
        activated (~1.1 TRX) before it can be used."""
        # write_transaction, not a bare session context: closing a session does
        # not commit, so a bare block would print addresses that were never
        # stored and then report an exhausted pool on the next invoice.
        with self.sessions() as session, write_transaction(session):
            return seed_pool(
                session,
                self.settings,
                chain,
                start_index=start_index,
                count=count,
            )

    # -- watcher -----------------------------------------------------------
    def poll_once(self, chain: str | None = None) -> PollResult:
        """One synchronous pass. For tests, cron, or a bot with its own scheduler."""
        chains = [chain] if chain else self.settings.enabled_chains()
        watcher = Watcher(self.settings)
        try:
            return PollResult(
                chains={key: watcher.poll_chain(key) for key in chains}
            )
        finally:
            watcher.close()

    def start_watcher(self, *, poll_interval_seconds: int | None = None) -> bool:
        """Start the polling loop in a daemon thread. Idempotent.

        Returns True if this call started it, False if it was already running.
        The thread is a daemon, so a bot that forgets to call
        :meth:`stop_watcher` still exits cleanly on shutdown.
        """
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return False

            settings = self.settings
            if poll_interval_seconds is not None:
                settings = settings.model_copy(
                    update={"poll_interval_seconds": poll_interval_seconds}
                )

            watcher = Watcher(settings)
            thread = threading.Thread(
                target=self._run_watcher,
                args=(watcher,),
                name=f"payments-watcher-{settings.bot_id}",
                daemon=True,
            )
            self._watcher = watcher
            self._thread = thread
            thread.start()
            return True

    def _run_watcher(self, watcher: Watcher) -> None:
        try:
            watcher.run_forever()
        except Exception:
            # A crashed watcher must be loud: silence here looks exactly like
            # "nobody paid", which is the failure this whole package exists to
            # avoid.
            log.exception("watcher thread died; payments will not be observed")
        finally:
            watcher.close()

    def stop_watcher(self, *, timeout: float = 15.0) -> None:
        with self._lock:
            thread, watcher = self._thread, self._watcher
            self._thread = None
            self._watcher = None
        if watcher is not None:
            watcher.request_stop()
        if thread is not None and thread.is_alive():
            thread.join(timeout=timeout)
            if thread.is_alive():  # pragma: no cover - slow RPC in the last pass
                log.warning("watcher thread did not stop within %ss", timeout)

    @property
    def is_watching(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    # -- introspection -----------------------------------------------------
    def session(self) -> Session:
        """A raw session, for code that needs something this facade does not wrap."""
        return self.sessions()


__all__ = ["SETTLED_STATUSES", "Payments", "PollResult"]
