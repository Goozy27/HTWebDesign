"""Self-contained end-to-end demo / test.

Spins up, all inside one process on localhost:

* a target HTTP server (the "website" you are fetching),
* ``hops`` mix nodes on ephemeral ports,
* the SOCKS5 client with a circuit through every node,

then fetches from the target *through* the circuit over SOCKS5 and checks that
the bytes come back intact.  No external network access is required, so this
doubles as the project's integration test.
"""

from __future__ import annotations

import asyncio
import secrets

from .client import MixClient
from .directory import Directory, NodeConfig, NodeInfo
from .node import MixNode


async def _start_target() -> tuple[asyncio.AbstractServer, int, str]:
    token = secrets.token_hex(16)

    async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        # Read the request headers (until blank line) then reply.
        try:
            await reader.readuntil(b"\r\n\r\n")
        except (asyncio.IncompleteReadError, asyncio.LimitOverrunError):
            pass
        body = f"MIXNET_OK {token}".encode()
        resp = (
            b"HTTP/1.0 200 OK\r\n"
            b"Content-Type: text/plain\r\n"
            b"Content-Length: " + str(len(body)).encode() + b"\r\n\r\n" + body
        )
        writer.write(resp)
        await writer.drain()
        writer.close()

    server = await asyncio.start_server(handle, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    return server, port, token


async def _socks_fetch(proxy_port: int, host: str, port: int, request: bytes) -> bytes:
    reader, writer = await asyncio.open_connection("127.0.0.1", proxy_port)
    # SOCKS5 greeting (no auth).
    writer.write(b"\x05\x01\x00")
    await writer.drain()
    assert await reader.readexactly(2) == b"\x05\x00", "SOCKS greeting failed"
    # CONNECT to host:port as a domain name.
    host_b = host.encode()
    writer.write(b"\x05\x01\x00\x03" + bytes([len(host_b)]) + host_b + port.to_bytes(2, "big"))
    await writer.drain()
    reply = await reader.readexactly(10)
    assert reply[1] == 0x00, f"SOCKS connect failed (code {reply[1]})"
    # Send the HTTP request and read the whole response.
    writer.write(request)
    await writer.drain()
    data = await reader.read(-1)
    writer.close()
    return data


async def run_demo(hops: int = 3, mix_delay: float = 0.002) -> bool:
    servers: list[asyncio.AbstractServer] = []
    target_server, target_port, token = await _start_target()
    servers.append(target_server)

    # Bring up the mix nodes on ephemeral ports and record their real addresses.
    nodes: list[NodeInfo] = []
    node_servers: list[asyncio.AbstractServer] = []
    for i in range(hops):
        cfg = NodeConfig(name=f"node{i + 1}", host="127.0.0.1", port=0, private_key=_new_key())
        mix = MixNode(cfg, mix_delay_mean=mix_delay, cover_enabled=True, cover_interval_mean=0.3)
        srv = await mix.serve()
        real_port = srv.sockets[0].getsockname()[1]
        node_servers.append(srv)
        servers.append(srv)
        nodes.append(NodeInfo(name=cfg.name, host="127.0.0.1", port=real_port, public_key=cfg.public_key))

    directory = Directory(nodes=nodes)

    client = MixClient(directory, path_length=hops, listen_host="127.0.0.1", listen_port=0)
    await client.build_circuit([n.name for n in nodes])
    socks_server = await asyncio.start_server(client._handle_socks, "127.0.0.1", 0)
    servers.append(socks_server)
    socks_port = socks_server.sockets[0].getsockname()[1]

    request = b"GET / HTTP/1.0\r\nHost: target\r\n\r\n"
    ok = True
    try:
        # Two concurrent streams over the same circuit to exercise multiplexing.
        results = await asyncio.gather(
            _socks_fetch(socks_port, "127.0.0.1", target_port, request),
            _socks_fetch(socks_port, "127.0.0.1", target_port, request),
        )
        path = " -> ".join(n.name for n in nodes)
        for idx, data in enumerate(results, 1):
            body = data.split(b"\r\n\r\n", 1)[-1]
            good = body == f"MIXNET_OK {token}".encode()
            ok = ok and good
            print(f"stream {idx}: {'OK' if good else 'FAIL'}  ({len(data)} bytes)")
        print(f"path: client -> {path} -> target ({hops} hops)")
        print("RESULT:", "PASS" if ok else "FAIL")
    finally:
        if client.circuit:
            await client.circuit.close()
        for srv in servers:
            srv.close()
        # Give background tasks a tick to unwind.
        await asyncio.sleep(0.05)
    return ok


def _new_key() -> bytes:
    from .crypto import generate_identity

    priv, _ = generate_identity()
    return priv


if __name__ == "__main__":
    asyncio.run(run_demo())
