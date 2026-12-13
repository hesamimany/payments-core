"""Watcher tests with an injected adapter (no network, no chain).

The adapter boundary is where chain-specific address rules leak upward. EVM
addresses are case-insensitive; Tron base58 is not, and lower-casing one
produces a string that is not an address at all. The watcher used to do exactly
that, so every Tron invoice would have failed to match its own payment.
"""

from __future__ import annotations

from payments_core.chains.base import ChainAdapter, Transfer
from payments_core.config import CHAINS, Settings
from payments_core.invoices import create_invoice
from payments_core.models import AddressLease, AddressState, Invoice
from payments_core.watcher import Watcher

# Real-case Tron base58 address. Lower-casing it yields an invalid address.
TRON_ADDRESS = "TUEZSdKsoDHQMeZwihtdoBiN46zxhGWYdH"
TRON_SENDER = "TVF2Mp9QY7FEGTnr3DBpFLobA6jguHyMvi"


class FakeAdapter(ChainAdapter):
    def __init__(self, chain_key: str, transfers: list[Transfer], head: int = 1000) -> None:
        super().__init__(CHAINS[chain_key], "https://fake.invalid")
        self.transfers = transfers
        self.head = head
        self.seen_addresses: list[list[str]] = []

    def latest_block(self) -> int:
        return self.head

    def fetch_transfers(
        self, addresses: list[str], from_block: int, to_block: int
    ) -> list[Transfer]:
        self.seen_addresses.append(list(addresses))
        return [t for t in self.transfers if t.to_address in addresses]

    def native_balance(self, address: str) -> int:
        return 0


def _pool_invoice(session, settings: Settings, chain: str, address: str, amount: str) -> Invoice:
    session.add(
        AddressLease(
            chain=chain,
            address=address,
            derivation_index=0,
            state=AddressState.FREE.value,
            activated=True,
        )
    )
    session.commit()
    invoice = create_invoice(
        session, settings, bot_id="bot-a", user_id="u1", chain=chain, amount=amount
    )
    session.commit()
    return invoice


def test_watcher_hands_tron_addresses_to_the_adapter_verbatim(session, settings):
    invoice = _pool_invoice(session, settings, "tron", TRON_ADDRESS, "5")
    transfer = Transfer(
        chain="tron",
        tx_id="tx1",
        log_index=0,
        from_address=TRON_SENDER,
        to_address=TRON_ADDRESS,
        amount_atoms=5_000_000,
        block_number=999,
        block_hash="",
        confirmations=19,
    )
    adapter = FakeAdapter("tron", [transfer])

    watcher = Watcher(settings, adapters={"tron": adapter})
    try:
        counters = watcher.poll_chain("tron")
    finally:
        watcher.close()

    # The exact base58 string, not a lower-cased copy of it.
    assert adapter.seen_addresses == [[TRON_ADDRESS]]
    assert counters["transfers"] == 1
    assert counters["settled"] == 1

    session.expire_all()
    settled = session.get(Invoice, invoice.id)
    assert settled is not None
    assert settled.received_atoms == 5_000_000
    assert settled.status == "paid"


def test_watcher_matches_checksummed_evm_addresses_case_insensitively(session, settings):
    # The EVM checksum is a typo guard, not identity: a checksummed invoice
    # address and a lower-case log address are the same account.
    checksummed = "0x9858EfFD232B4033E47d90003D41EC34EcaEda94"
    invoice = _pool_invoice(session, settings, "bsc", checksummed, "5")
    transfer = Transfer(
        chain="bsc",
        tx_id="0xtx1",
        log_index=0,
        from_address="0x" + "11" * 20,
        to_address=checksummed.lower(),
        amount_atoms=5 * 10**18,
        block_number=999,
        block_hash="0xblockhash",
        confirmations=25,
    )
    adapter = FakeAdapter("bsc", [transfer])

    watcher = Watcher(settings, adapters={"bsc": adapter})
    try:
        counters = watcher.poll_chain("bsc")
    finally:
        watcher.close()

    assert counters["settled"] == 1
    session.expire_all()
    settled = session.get(Invoice, invoice.id)
    assert settled is not None
    assert settled.status == "paid"
