"""Shared fixtures: an isolated SQLite database per test.

The xpubs below are derived from the standard BIP39 test mnemonic
("abandon abandon ... about") at the account level, so the addresses are
independently reproducible rather than invented.

.. warning::

   That mnemonic is published in BIP39 and is used by test suites everywhere, so
   the addresses below are public and **must never be funded**. Anyone can spend
   from them. It is here only because a known vector proves the derivation is
   correct against an external reference; a made-up xpub would prove nothing.
"""

from __future__ import annotations

from decimal import Decimal

import pytest

from payments_core.config import get_settings
from payments_core.db import init_schema, make_engine, make_session_factory

# m/44'/60'/0' from the BIP39 test mnemonic.
TEST_EVM_XPUB = (
    "xpub6DCoCpSuQZB2jawqnGMEPS63ePKWkwWPH4TU45Q7LPXWuNd8TMtVxRrgjtEshuqpK3mdhaWHPF"
    "sBngh5GFZaM6si3yZdUsT8ddYM3PwnATt"
)
# m/44'/195'/0' from the same mnemonic.
TEST_TRON_XPUB = (
    "xpub6D1AabNHCupeiLM65ZR9UStMhJ1vCpyV4XbZdyhMZBiJXALQtmn9p42VTQckoHVn8WNqS7dqn"
    "JokZHAHcHGoaQgmv8D45oNUKx6DZMNZBCd"
)

# Independently known: m/44'/60'/0'/0/0 for that mnemonic.
TEST_EVM_ADDRESS_0 = "0x9858EfFD232B4033E47d90003D41EC34EcaEda94"


@pytest.fixture()
def settings(tmp_path):
    return get_settings(
        db_url=f"sqlite:///{tmp_path / 'test.db'}",
        evm_xpub_bsc=TEST_EVM_XPUB,
        tron_xpub=TEST_TRON_XPUB,
        invoice_ttl_seconds=1800,
        grace_seconds=3600,
        min_credit_usdt=Decimal("1"),
        sweep_threshold_usdt=Decimal("100"),
    )


@pytest.fixture()
def engine(settings):
    eng = make_engine(settings.db_url)
    init_schema(eng)
    yield eng
    eng.dispose()


@pytest.fixture()
def session_factory(engine):
    return make_session_factory(engine)


@pytest.fixture()
def session(session_factory):
    with session_factory() as s:
        yield s
