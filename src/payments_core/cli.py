"""Operator CLI. Deliberately small and non-networked.

Every subcommand except ``watch`` and ``sweep`` is a local database operation,
so an operator never needs a web admin panel — which would be another
authentication surface in front of money.
"""

from __future__ import annotations

import argparse
import json
import logging
import sys

from .config import CHAINS, get_settings
from .db import init_schema, make_engine, make_session_factory
from .invoices import cancel_invoice, create_invoice, seed_pool, to_view
from .models import AuditLog, Invoice, PaymentEvent
from .money import format_amount
from .sweeper import run_sweep


def _session():
    settings = get_settings()
    engine = make_engine(settings.db_url)
    init_schema(engine)
    return settings, engine, make_session_factory(engine)


def cmd_init_db(_args: argparse.Namespace) -> int:
    settings, engine, _ = _session()
    init_schema(engine)
    print(f"schema ready at {settings.db_url}")
    engine.dispose()
    return 0


def cmd_seed_pool(args: argparse.Namespace) -> int:
    settings, engine, sessions = _session()
    with sessions() as session:
        from .db import write_transaction

        with write_transaction(session):
            created = seed_pool(
                session,
                settings,
                args.chain,
                start_index=args.start_index,
                count=args.count,
            )
        for address in created:
            print(address)
        print(f"created {len(created)} leases on {args.chain}")
    engine.dispose()
    return 0


def cmd_create_invoice(args: argparse.Namespace) -> int:
    settings, engine, sessions = _session()
    with sessions() as session:
        invoice = create_invoice(
            session,
            settings,
            bot_id=args.bot_id,
            user_id=args.user_id,
            chain=args.chain,
            amount=args.amount,
            reference=args.reference,
            ttl_seconds=args.ttl,
        )
        view = to_view(session, invoice)
        print(
            json.dumps(
                {
                    "id": view.id,
                    "status": view.status,
                    "chain": view.chain,
                    "address": view.address,
                    "amount": view.expected_human,
                    "asset": view.asset,
                    "expires_at": view.expires_at.isoformat(),
                    "uri": view.amount_uri,
                },
                indent=2,
            )
        )
    engine.dispose()
    return 0


def cmd_show(args: argparse.Namespace) -> int:
    _settings, engine, sessions = _session()
    with sessions() as session:
        invoice = session.get(Invoice, args.invoice_id)
        if invoice is None:
            print(f"no such invoice: {args.invoice_id}", file=sys.stderr)
            engine.dispose()
            return 1
        decimals = CHAINS[invoice.chain].decimals
        print(f"id          {invoice.id}")
        print(f"bot/user    {invoice.bot_id} / {invoice.user_id}")
        print(f"chain       {invoice.chain} ({invoice.asset})")
        print(f"status      {invoice.status}")
        print(f"address     {invoice.address}")
        print(
            f"expected    {format_amount(invoice.expected_atoms, decimals)}"
            f"  received {format_amount(invoice.received_atoms, decimals)}"
            f"  credited {format_amount(invoice.credited_atoms, decimals)}"
        )
        print(f"expires     {invoice.expires_at.isoformat()}")
        events = session.query(PaymentEvent).filter_by(invoice_id=invoice.id).all()
        if events:
            print("events:")
            for event in events:
                print(
                    f"  {event.state:<10} {format_amount(event.amount_atoms, decimals):>12}"
                    f"  {event.tx_id[:16]}…  conf={event.confirmations}"
                )
    engine.dispose()
    return 0


def cmd_cancel(args: argparse.Namespace) -> int:
    _settings, engine, sessions = _session()
    with sessions() as session:
        ok = cancel_invoice(session, args.invoice_id, actor="operator")
    engine.dispose()
    print("cancelled" if ok else "not cancellable")
    return 0 if ok else 1


def cmd_audit(args: argparse.Namespace) -> int:
    _settings, engine, sessions = _session()
    with sessions() as session:
        query = session.query(AuditLog).order_by(AuditLog.id.desc()).limit(args.limit)
        for row in query:
            print(
                f"{row.at.isoformat()}  {row.actor:<9} {row.action:<24}"
                f" {row.invoice_id or '-'}  {row.detail or ''}"
            )
    engine.dispose()
    return 0


def cmd_watch(args: argparse.Namespace) -> int:
    from .watcher import Watcher

    settings = get_settings()
    logging.basicConfig(
        level=getattr(logging, settings.log_level.upper(), logging.INFO),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    watcher = Watcher(settings)
    try:
        watcher.run_forever(max_iterations=args.iterations)
    finally:
        watcher.close()
    return 0


def cmd_sweep(args: argparse.Namespace) -> int:
    settings = get_settings()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    results = run_sweep(
        settings,
        destination=args.destination,
        chain_keys=args.chain or None,
        dry_run=not args.execute,
    )
    print(json.dumps(results, indent=2, default=str))
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="payments-core",
        description="Self-custodial crypto invoicing for Telegram bots",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("init-db", help="create tables")
    p.set_defaults(func=cmd_init_db)

    p = sub.add_parser("seed-pool", help="pre-derive / pre-activate addresses")
    p.add_argument("--chain", required=True, choices=sorted(CHAINS))
    p.add_argument("--start-index", type=int, default=0)
    p.add_argument("--count", type=int, default=10)
    p.set_defaults(func=cmd_seed_pool)

    p = sub.add_parser("create-invoice", help="create an invoice (testing/ops)")
    p.add_argument("--chain", required=True, choices=sorted(CHAINS))
    p.add_argument("--amount", required=True, help="human amount, e.g. 12.50")
    p.add_argument("--bot-id", default="cli")
    p.add_argument("--user-id", default="cli")
    p.add_argument("--reference")
    p.add_argument("--ttl", type=int)
    p.set_defaults(func=cmd_create_invoice)

    p = sub.add_parser("show", help="inspect an invoice and its events")
    p.add_argument("invoice_id")
    p.set_defaults(func=cmd_show)

    p = sub.add_parser("cancel", help="cancel an open invoice")
    p.add_argument("invoice_id")
    p.set_defaults(func=cmd_cancel)

    p = sub.add_parser("audit", help="tail the append-only audit log")
    p.add_argument("--limit", type=int, default=50)
    p.set_defaults(func=cmd_audit)

    p = sub.add_parser("watch", help="run the chain watcher")
    p.add_argument("--iterations", type=int, help="stop after N passes (testing)")
    p.set_defaults(func=cmd_watch)

    p = sub.add_parser("sweep", help="consolidate settled addresses")
    p.add_argument("--destination", required=True)
    p.add_argument("--chain", action="append", choices=sorted(CHAINS))
    p.add_argument(
        "--execute",
        action="store_true",
        help="actually sign and broadcast (default is a dry run)",
    )
    p.set_defaults(func=cmd_sweep)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
