"""Operational helpers: validate a directory by probing every node.

``ping_node`` performs a real one-hop handshake against a node: it sends a
CREATE cell and checks that the node answers with a CREATED cell carrying the
*correct* authentication tag.  Because that tag can only be produced with the
node's private key, a successful ping proves three things at once:

* the advertised address is reachable,
* something is actually speaking the mixnet protocol there, and
* it holds the private key matching the public key in the directory
  (i.e. nobody swapped the entry out from under you).
"""

from __future__ import annotations

import asyncio
import random

from .crypto import client_handshake
from .directory import Directory, NodeInfo
from .protocol import F_CREATE, F_CREATED, F_PADDING, read_frame, write_frame


async def ping_node(info: NodeInfo, timeout: float = 5.0) -> float:
    """Return the handshake round-trip time in seconds, or raise on failure."""
    loop = asyncio.get_running_loop()
    started = loop.time()
    reader, writer = await asyncio.wait_for(
        asyncio.open_connection(info.host, info.port), timeout
    )
    try:
        eph_pub, keys = client_handshake(info.public_key)
        await write_frame(writer, random.getrandbits(32), F_CREATE, eph_pub)
        while True:
            frame = await asyncio.wait_for(read_frame(reader), timeout)
            if frame is None:
                raise ConnectionError("connection closed during handshake")
            if frame.ftype == F_PADDING:
                continue  # ignore cover traffic
            break
        if frame.ftype != F_CREATED:
            raise ConnectionError(f"unexpected frame type {frame.ftype}")
        if frame.body != keys.auth:
            raise ConnectionError("authentication tag mismatch (wrong key?)")
        return loop.time() - started
    finally:
        writer.close()


async def check_directory(directory: Directory, timeout: float = 5.0) -> bool:
    """Probe every node; print a per-node report.  True if all pass."""
    all_ok = True
    for info in directory.nodes:
        try:
            rtt = await ping_node(info, timeout)
            print(f"  OK    {info.name:<16} {info.host}:{info.port}  ({rtt * 1000:.0f} ms)")
        except Exception as exc:  # noqa: BLE001
            all_ok = False
            print(f"  FAIL  {info.name:<16} {info.host}:{info.port}  -> {exc}")
    return all_ok
