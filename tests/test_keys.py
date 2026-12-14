"""Seed handling: the one place a seed is touched, and it only ever yields xpubs.

These tests pin two things a public library must not get wrong:

* the derivation matches the published BIP39/BIP44 test vectors, so a user's
  funds land where their wallet says they will;
* a seed phrase pasted into an xpub setting is refused with a message that names
  the real problem, instead of a BIP32 parsing error — because that paste puts a
  seed in a bot's environment file, and a leaked seed is a drained wallet.
"""

from __future__ import annotations

import pytest

from payments_core import (
    MnemonicError,
    account_path,
    get_settings,
    seed_fingerprint,
    xpub_from_mnemonic,
    xpubs_from_mnemonic,
)
from payments_core.config import CHAINS
from payments_core.keys import looks_like_mnemonic, validate_mnemonic

# The BIP39 reference mnemonic. Its derived values are published, so this is a
# real check that the derivation is right rather than merely self-consistent.
#
# Never send funds to the addresses derived from it: the mnemonic is public.
MNEMONIC = (
    "abandon abandon abandon abandon abandon abandon abandon abandon abandon "
    "abandon abandon about"
)
# m/44'/60'/0' and m/44'/195'/0' of that mnemonic, independently known.
EVM_XPUB_0 = (
    "xpub6DCoCpSuQZB2jawqnGMEPS63ePKWkwWPH4TU45Q7LPXWuNd8TMtVxRrgjtEshuqpK3mdhaWHPF"
    "sBngh5GFZaM6si3yZdUsT8ddYM3PwnATt"
)
TRON_XPUB_0 = (
    "xpub6D1AabNHCupeiLM65ZR9UStMhJ1vCpyV4XbZdyhMZBiJXALQtmn9p42VTQckoHVn8WNqS7dqn"
    "JokZHAHcHGoaQgmv8D45oNUKx6DZMNZBCd"
)
MASTER_FINGERPRINT = "73c5da0a"


# -- derivation is correct -------------------------------------------------


def test_the_published_vectors_are_reproduced():
    assert xpub_from_mnemonic(MNEMONIC, "bsc") == EVM_XPUB_0
    assert xpub_from_mnemonic(MNEMONIC, "tron") == TRON_XPUB_0


def test_all_evm_chains_share_one_xpub():
    # An address is the same on every EVM chain, so one xpub serves them all.
    # This is correct, and it is why the config can share one value.
    xpubs = xpubs_from_mnemonic(MNEMONIC)
    assert xpubs["bsc"] == xpubs["polygon"] == xpubs["ethereum"] == EVM_XPUB_0
    assert xpubs["tron"] == TRON_XPUB_0


def test_every_chain_gets_a_key():
    assert set(xpubs_from_mnemonic(MNEMONIC)) == set(CHAINS)


def test_a_chain_subset_can_be_requested():
    xpubs = xpubs_from_mnemonic(MNEMONIC, chains=["tron"])
    assert xpubs == {"tron": TRON_XPUB_0}


def test_different_accounts_give_different_keys():
    first = xpubs_from_mnemonic(MNEMONIC, account=0)
    second = xpubs_from_mnemonic(MNEMONIC, account=1)
    assert first["bsc"] != second["bsc"]
    assert first["tron"] != second["tron"]


def test_the_fingerprint_matches_the_published_value():
    assert seed_fingerprint(MNEMONIC) == MASTER_FINGERPRINT


def test_the_fingerprint_is_stable_and_short():
    # The point is comparing it with a wallet without revealing the seed.
    assert seed_fingerprint(MNEMONIC) == seed_fingerprint(MNEMONIC)
    assert len(seed_fingerprint(MNEMONIC)) == 8
    assert MNEMONIC.split()[0] not in seed_fingerprint(MNEMONIC)


def test_a_passphrase_changes_the_keys():
    # BIP39 passphrases ("the 25th word") must be honoured, or a user who set one
    # would be handed addresses their wallet does not control.
    plain = xpubs_from_mnemonic(MNEMONIC)
    # Not a credential: any second factor must change the derivation.
    protected = xpubs_from_mnemonic(MNEMONIC, passphrase="a-second-factor")  # noqa: S106
    assert plain["bsc"] != protected["bsc"]


def test_account_paths_are_reported_correctly():
    assert account_path("bsc") == "m/44'/60'/0'"
    assert account_path("tron") == "m/44'/195'/0'"
    assert account_path("polygon", 3) == "m/44'/60'/3'"


def test_unknown_chains_and_negative_accounts_are_refused():
    with pytest.raises(KeyError):
        account_path("dogecoin")
    with pytest.raises(ValueError):
        account_path("bsc", -1)
    with pytest.raises(KeyError):
        xpub_from_mnemonic(MNEMONIC, "dogecoin")


# -- invalid input is refused clearly --------------------------------------


def test_a_bad_checksum_is_refused():
    broken = MNEMONIC.replace("about", "abandon")
    with pytest.raises(MnemonicError, match=r"checksum|not a valid"):
        validate_mnemonic(broken)


def test_an_unknown_word_is_refused():
    broken = MNEMONIC.replace("about", "banana")
    with pytest.raises(MnemonicError):
        validate_mnemonic(broken)


def test_an_empty_phrase_is_refused():
    with pytest.raises(MnemonicError):
        validate_mnemonic("   ")


def test_surrounding_whitespace_and_capitalisation_are_tolerated():
    # A paste artefact, not a mistake: wallets differ on both.
    assert validate_mnemonic(f"  {MNEMONIC.upper()}  \n") == MNEMONIC


def test_looks_like_a_mnemonic_is_a_shape_check_not_a_validation():
    """Deliberately weak: it only decides whether to give the helpful error.

    ``looks_like_mnemonic`` is used to catch a seed pasted into an xpub setting.
    It must be cheap and must never reject a real xpub, and it is fine for it to
    accept nonsense of the right shape — ``validate_mnemonic`` is what decides
    whether a phrase is actually usable.
    """
    assert looks_like_mnemonic(MNEMONIC)
    assert looks_like_mnemonic("a b c d e f g h i j k l")  # 12 words: right shape
    assert not looks_like_mnemonic("xpub6DCoCpSuQZB2jawqnGMEPS63ePKWkwWPH4TU45Q7LPX")
    assert not looks_like_mnemonic("hello world")
    assert not looks_like_mnemonic("")

    # ...and the weak check is backed by a real one.
    with pytest.raises(MnemonicError):
        validate_mnemonic("a b c d e f g h i j k l")


# -- a seed pasted where an xpub belongs -----------------------------------


@pytest.mark.parametrize(
    "field",
    ["evm_xpub_bsc", "evm_xpub_polygon", "evm_xpub_ethereum", "tron_xpub"],
)
def test_a_seed_in_an_xpub_setting_is_refused(field):
    """The mistake everyone makes once, caught before it reaches a config file.

    Without this the failure is an opaque BIP32 error, and the seed is sitting in
    the bot's environment — which is the whole threat model inverted.
    """
    with pytest.raises(Exception, match="looks like a seed phrase"):
        get_settings(**{field: MNEMONIC})


def test_the_rejection_names_the_remedy():
    with pytest.raises(Exception) as excinfo:
        get_settings(tron_xpub=MNEMONIC)
    message = str(excinfo.value)
    assert "payments-core keys" in message
    assert "Never put a seed" in message


def test_a_real_xpub_is_accepted():
    settings = get_settings(
        db_url="sqlite:///:memory:",
        evm_xpub_bsc=EVM_XPUB_0,
        tron_xpub=TRON_XPUB_0,
    )
    assert settings.xpub_for("bsc") == EVM_XPUB_0
    assert settings.xpub_for("tron") == TRON_XPUB_0
    assert settings.enabled_chains() == ["tron", "bsc"]
