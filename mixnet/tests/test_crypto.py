"""Unit tests for the crypto layer (run under pytest or standalone)."""

from __future__ import annotations

from mixnet.crypto import (
    DirectionalCipher,
    client_handshake,
    generate_identity,
    node_handshake,
    public_from_private,
)


def test_identity_roundtrip():
    priv, pub = generate_identity()
    assert len(priv) == 32 and len(pub) == 32
    assert public_from_private(priv) == pub


def test_handshake_agreement():
    node_priv, node_pub = generate_identity()
    eph_pub, client_keys = client_handshake(node_pub)
    node_keys = node_handshake(node_priv, eph_pub)
    assert client_keys.forward == node_keys.forward
    assert client_keys.backward == node_keys.backward
    assert client_keys.auth == node_keys.auth
    # forward and backward keys must differ
    assert client_keys.forward != client_keys.backward


def test_handshake_wrong_node_key_disagrees():
    _, node_pub = generate_identity()
    other_priv, _ = generate_identity()  # attacker without the real private key
    _eph_pub, client_keys = client_handshake(node_pub)
    wrong = node_handshake(other_priv, _eph_pub)
    assert client_keys.auth != wrong.auth  # authentication would fail


def test_directional_cipher_lockstep():
    key = generate_identity()[0]
    enc = DirectionalCipher(key)
    dec = DirectionalCipher(key)
    messages = [b"", b"a", b"hello world", bytes(range(256))]
    for m in messages:
        assert dec.decrypt(enc.encrypt(m)) == m


def test_directional_cipher_out_of_order_fails():
    key = generate_identity()[0]
    enc = DirectionalCipher(key)
    dec = DirectionalCipher(key)
    c0 = enc.encrypt(b"first")
    c1 = enc.encrypt(b"second")
    # Decrypting c1 before c0 uses the wrong (counter 0) nonce -> auth failure.
    try:
        dec.decrypt(c1)
    except Exception:
        return
    raise AssertionError("out-of-order decryption should have failed")


if __name__ == "__main__":
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            print(f"ok  {name}")
    print("all crypto tests passed")
