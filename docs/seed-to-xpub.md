# Seed → xpubs

This is the only step that touches your seed phrase, and it happens **once**, on a
machine you trust. The output is an xpub: a public key that can derive every
receiving address your wallet will ever use, and cannot spend a single atom.

```text
seed phrase ──(once, offline)──> account xpub ──(every run)──> addresses
   secret                          public, safe to store
```

The library never needs the seed again. If a bot host is compromised, the
attacker gets an xpub: they can *watch* your addresses, not empty them.

## With the CLI

```bash
payments-core keys
```

```text
Paste your BIP39 seed phrase and press Enter.
(It is read from stdin and never written anywhere.)

# master fingerprint 73c5da0a  (compare this with your wallet)
# account m/44'/<coin>'/0'

# tron
PAYMENTS_TRON_XPUB=xpub6D1AabNHCupei...

# bsc, ethereum, polygon
PAYMENTS_EVM_XPUB_BSC=xpub6DCoCpSuQZB2...
PAYMENTS_EVM_XPUB_ETHEREUM=xpub6DCoCpSuQZB2...
PAYMENTS_EVM_XPUB_POLYGON=xpub6DCoCpSuQZB2...
```

Notes on the behaviour:

- The phrase is read from **stdin**, never from `argv`. A seed on a command line
  ends up in shell history and in `ps` output.
- Nothing is written to disk and the phrase is never echoed back.
- The **fingerprint** (`73c5da0a`) is a short, non-reversible digest of the master
  key. Compare it with what your wallet shows to confirm you pasted the right
  seed — without printing the seed.
- EVM chains share a derivation path, so they share one xpub. That is correct: an
  address is the same on BSC, Polygon and Ethereum.

## In Python

```python
from payments_core import xpubs_from_mnemonic, seed_fingerprint, account_path

xpubs = xpubs_from_mnemonic("your twelve words ...")
xpubs["tron"]     # xpub6D1AabNHCupei...
xpubs["bsc"]      # xpub6DCoCpSuQZB2...

seed_fingerprint("your twelve words ...")   # '73c5da0a'
account_path("tron")                        # "m/44'/195'/0'"
```

| Function | Purpose |
|---|---|
| `xpubs_from_mnemonic(mnemonic, *, account=0, passphrase="", chains=None)` | account xpubs for every chain, one per coin type |
| `xpub_from_mnemonic(mnemonic, chain, *, account=0, passphrase="")` | one chain's account xpub |
| `seed_fingerprint(mnemonic, *, passphrase="")` | 8-hex master fingerprint |
| `account_path(chain, account=0)` | the BIP44 path being used |

A BIP39 **passphrase** ("the 25th word") is honoured. If you set one in your
wallet and omit it here, you will be handed addresses your wallet does not
control — so if your wallet asks for a passphrase on unlock, pass the same value.

The derivation is verified against the published BIP39/BIP44 test vectors in
`tests/test_keys.py`, so this is checked against an external reference rather than
against itself.

## One xpub per bot, or one seed with offsets

If every bot gets **its own wallet** — its own seed, its own xpubs — you are done.
Nothing else to configure.

If several bots share **one wallet**, they share one address space, and you must
partition it. See [Multiple bots](multiple-bots.md); the short version is
`PAYMENTS_DERIVATION_OFFSET` per bot, or one account-level xpub per bot
(`m/44'/60'/1'`, `/2'`, …).

## If your seed is already in a hardware wallet

You do not need to type the phrase anywhere. Most hardware wallets and wallet
apps will export an account xpub for a given path. Ask for:

- EVM: `m/44'/60'/0'`
- Tron: `m/44'/195'/0'`

Paste the `xpub…` value into the corresponding `PAYMENTS_*_XPUB` setting. This is
the safest path: the seed never leaves the device.

## Common mistakes

!!! warning "A seed pasted into an xpub setting"
    Refused at startup, by name:

    ```text
    PAYMENTS_EVM_XPUB_BSC looks like a seed phrase, not an xpub. Never put a seed
    in the watcher's configuration. Run `payments-core keys` once on a trusted
    machine and paste the xpub it prints.
    ```

!!! warning "The wrong derivation path"
    An xpub from `m/44'/60'/0'` and one from `m/44'/60'/1'` are different
    wallets. If the addresses your bot shows do not match your wallet's
    "receive" address, check the account index before you take a payment.

!!! warning "Passphrase omitted"
    If your wallet uses a BIP39 passphrase, pass it. Otherwise the derived
    addresses belong to a different (empty) wallet.

!!! danger "Seed in a container image, a database, or a chat message"
    There is no revocation for a leaked seed. If one leaks, treat the wallet as
    compromised and move the funds to a new seed immediately.
