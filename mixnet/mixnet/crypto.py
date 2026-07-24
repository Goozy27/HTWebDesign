"""Cryptographic primitives for the mixnet overlay.

The design follows classic onion routing (Tor-style telescoping circuits) with
per-hop, per-direction AEAD keys:

* Each mix node owns a long-term X25519 *identity* keypair.  Its public key is
  its address in the directory.
* To build a circuit the client performs an X25519 handshake with every hop
  using a fresh ephemeral key.  From the shared secret we derive two ChaCha20-
  Poly1305 keys (forward = client->exit, backward = exit->client) plus an
  authentication tag that proves to the client that the node actually holds the
  matching identity private key (one-sided authentication; the client stays
  anonymous).
* Payload cells are wrapped in one AEAD layer per hop.  Nonces are implicit
  monotonic counters kept in lock-step on both ends of a link, so no nonce ever
  travels on the wire.

None of this is home-rolled crypto: X25519, HKDF-SHA256 and ChaCha20-Poly1305
all come from `cryptography` (libssl/OpenSSL under the hood).
"""

from __future__ import annotations

import os
from dataclasses import dataclass

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric.x25519 import (
    X25519PrivateKey,
    X25519PublicKey,
)
from cryptography.hazmat.primitives.ciphers.aead import ChaCha20Poly1305
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from cryptography.hazmat.primitives.serialization import (
    Encoding,
    NoEncryption,
    PrivateFormat,
    PublicFormat,
)

# Size, in bytes, that every AEAD layer adds to a message (Poly1305 tag).
AEAD_OVERHEAD = 16

# HKDF context string; bump the version if the wire format ever changes.
_KDF_INFO = b"mixnet-overlay/v1/circuit-keys"


# --------------------------------------------------------------------------- #
# Identity keys
# --------------------------------------------------------------------------- #
def generate_identity() -> tuple[bytes, bytes]:
    """Return a fresh ``(private_bytes, public_bytes)`` X25519 identity keypair."""
    priv = X25519PrivateKey.generate()
    priv_raw = priv.private_bytes(Encoding.Raw, PrivateFormat.Raw, NoEncryption())
    pub_raw = priv.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
    return priv_raw, pub_raw


def public_from_private(private_bytes: bytes) -> bytes:
    """Derive the raw public key belonging to ``private_bytes``."""
    priv = X25519PrivateKey.from_private_bytes(private_bytes)
    return priv.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)


# --------------------------------------------------------------------------- #
# Handshake
# --------------------------------------------------------------------------- #
@dataclass
class HopKeys:
    """Symmetric material shared between the client and a single hop."""

    forward: bytes  # 32-byte key, client -> exit direction
    backward: bytes  # 32-byte key, exit -> client direction
    auth: bytes  # 32-byte node authentication tag


def _kdf(shared: bytes, node_pub: bytes, eph_pub: bytes) -> HopKeys:
    material = HKDF(
        algorithm=hashes.SHA256(),
        length=96,
        salt=node_pub,
        info=_KDF_INFO + eph_pub,
    ).derive(shared)
    return HopKeys(forward=material[0:32], backward=material[32:64], auth=material[64:96])


def client_handshake(node_pub: bytes) -> tuple[bytes, HopKeys]:
    """Client side of the handshake.

    Returns ``(ephemeral_public_bytes, hop_keys)``.  The ephemeral public key is
    sent to the node inside a CREATE/EXTEND cell; ``hop_keys.auth`` is compared
    against the tag the node echoes back to authenticate it.
    """
    eph = X25519PrivateKey.generate()
    eph_pub = eph.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
    shared = eph.exchange(X25519PublicKey.from_public_bytes(node_pub))
    return eph_pub, _kdf(shared, node_pub, eph_pub)


def node_handshake(node_private: bytes, eph_pub: bytes) -> HopKeys:
    """Node side of the handshake for an incoming CREATE cell."""
    priv = X25519PrivateKey.from_private_bytes(node_private)
    node_pub = priv.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
    shared = priv.exchange(X25519PublicKey.from_public_bytes(eph_pub))
    return _kdf(shared, node_pub, eph_pub)


# --------------------------------------------------------------------------- #
# Layer cipher
# --------------------------------------------------------------------------- #
class DirectionalCipher:
    """One AEAD key with an implicit, monotonically increasing nonce counter.

    Both peers create the cipher at counter 0 and call :meth:`encrypt` /
    :meth:`decrypt` in the exact same order, so the nonce never needs to travel
    on the wire.  TCP's in-order delivery keeps the two counters in lock-step.
    """

    __slots__ = ("_aead", "_counter")

    def __init__(self, key: bytes) -> None:
        self._aead = ChaCha20Poly1305(key)
        self._counter = 0

    def _next_nonce(self) -> bytes:
        nonce = self._counter.to_bytes(12, "little")
        self._counter += 1
        return nonce

    def encrypt(self, plaintext: bytes) -> bytes:
        return self._aead.encrypt(self._next_nonce(), plaintext, None)

    def decrypt(self, ciphertext: bytes) -> bytes:
        return self._aead.decrypt(self._next_nonce(), ciphertext, None)


def random_bytes(n: int) -> bytes:
    return os.urandom(n)
