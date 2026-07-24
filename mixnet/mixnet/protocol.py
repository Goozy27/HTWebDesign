"""Wire format for the mixnet overlay.

Two nested layers of framing:

1. **Link frames** travel between two adjacent parties over a single TCP link
   and are demultiplexed by a per-link circuit id::

       +--------+-----------+--------+------------------+
       | len(2) | circ_id(4)| type(1)|   body (len-5)   |
       +--------+-----------+--------+------------------+

   ``len`` is the big-endian length of everything after it.  Link frame types:
   CREATE, CREATED, RELAY, DESTROY, PADDING.

2. **Relay cells** are the fixed-size plaintext hidden inside the onion layers
   of a RELAY frame.  They carry the end-to-end (or hop-to-hop, for EXTEND)
   commands::

       +-----------+--------+----------+---------------------------+
       | stream(2) | cmd(1) | dlen(2)  |  data (padded to fixed)   |
       +-----------+--------+----------+---------------------------+

   Every relay cell is exactly ``RELAY_CELL_LEN`` bytes *before* onion
   encryption, so an on-link observer only ever sees uniformly sized frames.
"""

from __future__ import annotations

import asyncio
import struct
from dataclasses import dataclass

from .crypto import AEAD_OVERHEAD, random_bytes

# --------------------------------------------------------------------------- #
# Constants
# --------------------------------------------------------------------------- #
CIRC_ID_LEN = 4

# Link frame types.
F_CREATE = 1
F_CREATED = 2
F_RELAY = 3
F_DESTROY = 4
F_PADDING = 5

# Relay cell commands.
R_BEGIN = 1  # client -> exit: open a TCP stream to (host, port)
R_DATA = 2  # both ways: stream payload
R_END = 3  # both ways: stream closed
R_CONNECTED = 4  # exit -> client: stream is up
R_EXTEND = 5  # client -> last hop: extend the circuit by one node
R_EXTENDED = 6  # last hop -> client: extension done, carries auth tag
R_DROP = 7  # client -> exit: cover traffic, silently discarded
R_BEGIN_FAILED = 8  # exit -> client: could not connect

# A relay cell is a fixed 512 bytes of plaintext.
RELAY_HEADER = struct.Struct("!HBH")  # stream_id, cmd, data_len
RELAY_CELL_LEN = 512
RELAY_DATA_LEN = RELAY_CELL_LEN - RELAY_HEADER.size  # 507 usable payload bytes

# Largest onion (entry link) = plaintext + one AEAD tag per hop.  With the
# default 3-hop path that is 512 + 48 = 560 bytes; leave head room for longer
# paths.  Link PADDING frames are padded to this size so every link looks alike.
MAX_HOPS = 8
PADDED_BODY_LEN = RELAY_CELL_LEN + AEAD_OVERHEAD * MAX_HOPS


@dataclass
class Frame:
    circ_id: int
    ftype: int
    body: bytes


# --------------------------------------------------------------------------- #
# Link framing
# --------------------------------------------------------------------------- #
def encode_frame(circ_id: int, ftype: int, body: bytes) -> bytes:
    payload = circ_id.to_bytes(CIRC_ID_LEN, "big") + bytes([ftype]) + body
    if len(payload) > 0xFFFF:
        raise ValueError("frame too large")
    return len(payload).to_bytes(2, "big") + payload


async def read_frame(reader: asyncio.StreamReader) -> Frame | None:
    """Read one link frame; return ``None`` on a clean EOF."""
    try:
        header = await reader.readexactly(2)
    except asyncio.IncompleteReadError:
        return None
    length = int.from_bytes(header, "big")
    try:
        payload = await reader.readexactly(length)
    except asyncio.IncompleteReadError:
        return None
    circ_id = int.from_bytes(payload[:CIRC_ID_LEN], "big")
    ftype = payload[CIRC_ID_LEN]
    body = payload[CIRC_ID_LEN + 1 :]
    return Frame(circ_id=circ_id, ftype=ftype, body=body)


async def write_frame(
    writer: asyncio.StreamWriter, circ_id: int, ftype: int, body: bytes
) -> None:
    writer.write(encode_frame(circ_id, ftype, body))
    await writer.drain()


def padding_frame(circ_id: int) -> bytes:
    """A cover-traffic frame sized like a full onion cell."""
    return encode_frame(circ_id, F_PADDING, random_bytes(PADDED_BODY_LEN))


# --------------------------------------------------------------------------- #
# Relay cells
# --------------------------------------------------------------------------- #
def build_relay_cell(stream_id: int, cmd: int, data: bytes = b"") -> bytes:
    """Pack a fixed-size relay cell, zero/rand padded to ``RELAY_CELL_LEN``."""
    if len(data) > RELAY_DATA_LEN:
        raise ValueError("relay payload exceeds cell capacity")
    header = RELAY_HEADER.pack(stream_id, cmd, len(data))
    pad = random_bytes(RELAY_DATA_LEN - len(data))
    return header + data + pad


def parse_relay_cell(cell: bytes) -> tuple[int, int, bytes]:
    """Return ``(stream_id, cmd, data)`` from a decrypted relay cell."""
    stream_id, cmd, dlen = RELAY_HEADER.unpack(cell[: RELAY_HEADER.size])
    body = cell[RELAY_HEADER.size : RELAY_HEADER.size + dlen]
    return stream_id, cmd, body


# --------------------------------------------------------------------------- #
# EXTEND payload helpers
# --------------------------------------------------------------------------- #
def encode_extend(host: str, port: int, eph_pub: bytes) -> bytes:
    host_b = host.encode()
    return (
        bytes([len(host_b)])
        + host_b
        + port.to_bytes(2, "big")
        + eph_pub  # 32 bytes
    )


def decode_extend(data: bytes) -> tuple[str, int, bytes]:
    hlen = data[0]
    host = data[1 : 1 + hlen].decode()
    off = 1 + hlen
    port = int.from_bytes(data[off : off + 2], "big")
    eph_pub = data[off + 2 : off + 34]
    return host, port, eph_pub


def encode_begin(host: str, port: int) -> bytes:
    host_b = host.encode()
    return bytes([len(host_b)]) + host_b + port.to_bytes(2, "big")


def decode_begin(data: bytes) -> tuple[str, int]:
    hlen = data[0]
    host = data[1 : 1 + hlen].decode()
    port = int.from_bytes(data[1 + hlen : 3 + hlen], "big")
    return host, port
