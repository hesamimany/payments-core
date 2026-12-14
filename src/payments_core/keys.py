"""Seed phrase → account xpubs. The one place a seed is ever touched.

The library is **watch-only**: the bot, the watcher and the sweeper-planning code
read xpubs and cannot spend a single atom. This module exists so you can get those
xpubs from the thing you actually wrote down.

Use it once, on a machine you trust, and put the *xpubs* in your bot's
configuration. The seed phrase itself must never end up in a bot's environment, a
database, a container image, or a chat message — a seed that leaks is not
revocable, it is a drained wallet.

    from payments_core import xpubs_from_mnemonic

    xpubs = xpubs_from_mnemonic(my_seed_phrase)      # m/44'/<coin>'/0'
    xpubs["bsc"]    # xpub6...
    xpubs["tron"]   # xpub6...

Prefer the CLI, which reads the phrase from stdin so it never lands in your shell
history:

    payments-core keys            # then paste the phrase and press Enter

Nothing here signs, and there is no function that returns a private key. If you
need to spend, that belongs on a separate host with a separate key, which is the
whole point of the split.
"""

from __future__ import annotations

from bip_utils import (
    Bip32Slip10Secp256k1,
    Bip39Languages,
    Bip39MnemonicValidator,
    Bip39SeedGenerator,
    Bip44,
    Bip44Coins,
    Bip44Levels,
)

from .config import CHAINS

__all__ = [
    "MnemonicError",
    "account_path",
    "looks_like_mnemonic",
    "seed_fingerprint",
    "validate_mnemonic",
    "xpub_from_mnemonic",
    "xpubs_from_mnemonic",
]

# Chains whose addresses derive from a secp256k1 BIP44 path. All of them today,
# but stated explicitly so adding a non-BIP44 chain is a deliberate change.
_COINS = {
    "evm": Bip44Coins.ETHEREUM,
    "tron": Bip44Coins.TRON,
}

_WORDS_PER_MNEMONIC = {12, 15, 18, 21, 24}


class MnemonicError(ValueError):
    """The phrase is not a valid BIP39 mnemonic."""


def looks_like_mnemonic(value: str) -> bool:
    """Cheap shape check, for catching a seed pasted into an xpub setting.

    Not validation — a 12-word phrase of garbage looks like a mnemonic too. The
    point is to fail with a useful message instead of a BIP32 parsing error.
    """
    words = value.strip().split()
    return len(words) in _WORDS_PER_MNEMONIC and all(w.isalpha() for w in words)


def validate_mnemonic(mnemonic: str, *, passphrase: str = "") -> str:
    """Normalise and validate. Returns the phrase with whitespace collapsed."""
    normalised = " ".join(mnemonic.split())
    if not normalised:
        raise MnemonicError("empty mnemonic")
    if looks_like_mnemonic(normalised):
        # Normalise case before the checksum test: wordlists are lower case, and
        # a capitalised phrase is a common paste artefact rather than a mistake.
        candidate = normalised.lower()
        if Bip39MnemonicValidator(Bip39Languages.ENGLISH).IsValid(candidate):
            return candidate
    raise MnemonicError(
        "not a valid BIP39 English mnemonic (wrong word count, an unknown word, "
        "or a bad checksum — a single mistyped word is enough)"
    )


def seed_fingerprint(mnemonic: str, *, passphrase: str = "") -> str:
    """The master key fingerprint, e.g. ``73c5da0a``.

    A short, non-reversible digest you can compare against what your wallet shows
    to confirm you pasted the right phrase — without printing the phrase.
    """
    seed = Bip39SeedGenerator(validate_mnemonic(mnemonic, passphrase=passphrase)).Generate(
        passphrase
    )
    return Bip32Slip10Secp256k1.FromSeed(seed).PublicKey().FingerPrint().ToHex()


def account_path(chain_key: str, account: int = 0) -> str:
    """BIP44 account path for a chain, e.g. ``m/44'/60'/0'``."""
    if chain_key not in CHAINS:
        raise KeyError(f"unknown chain {chain_key!r}; known: {sorted(CHAINS)}")
    if account < 0:
        raise ValueError("account index must be non-negative")
    return f"m/44'/{CHAINS[chain_key].coin_index}'/{account}'"


def xpub_from_mnemonic(
    mnemonic: str,
    chain_key: str,
    *,
    account: int = 0,
    passphrase: str = "",
) -> str:
    """The account-level xpub for one chain (what ``PAYMENTS_*_XPUB`` wants)."""
    if chain_key not in CHAINS:
        raise KeyError(f"unknown chain {chain_key!r}; known: {sorted(CHAINS)}")
    seed = Bip39SeedGenerator(validate_mnemonic(mnemonic, passphrase=passphrase)).Generate(
        passphrase
    )
    coin = _COINS[CHAINS[chain_key].kind]
    node = Bip44.FromSeed(seed, coin).Purpose().Coin().Account(account)
    assert node.Level() == Bip44Levels.ACCOUNT
    return node.PublicKey().ToExtended()


def xpubs_from_mnemonic(
    mnemonic: str,
    *,
    account: int = 0,
    passphrase: str = "",
    chains: list[str] | None = None,
) -> dict[str, str]:
    """Account-level xpubs for every chain, from one seed phrase.

    EVM chains share a derivation path, so they share one xpub: the same value
    under ``bsc``, ``polygon`` and ``ethereum``. That is correct, not a bug — an
    address is the same on every EVM chain — and it is why one xpub can serve
    several EVM chains in the config.

    ``account`` selects ``m/44'/<coin>'/<account>'``: pass 1, 2, … to give a bot
    its own account instead of partitioning by derivation index.
    """
    keys = list(chains) if chains else list(CHAINS)
    # Derive once per coin type, not once per chain name.
    by_kind: dict[str, str] = {}
    out: dict[str, str] = {}
    for chain_key in keys:
        kind = CHAINS[chain_key].kind
        if kind not in by_kind:
            by_kind[kind] = xpub_from_mnemonic(
                mnemonic, chain_key, account=account, passphrase=passphrase
            )
        out[chain_key] = by_kind[kind]
    return out
