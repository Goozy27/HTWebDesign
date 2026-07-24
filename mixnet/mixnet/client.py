"""The local client: builds circuits and exposes a SOCKS5 proxy.

Applications on your PC point at the SOCKS5 listener (default
``127.0.0.1:1080``).  Every TCP stream they open is multiplexed over one onion
circuit through a random path of mix nodes.  The client wraps outgoing cells in
one AEAD layer per hop (innermost = exit) and unwraps the layers on the way
back.
"""

from __future__ import annotations

import asyncio
import contextlib
import ipaddress
import logging
import random
import socket
import struct

from .crypto import DirectionalCipher, HopKeys, client_handshake
from .directory import Directory, NodeInfo
from .protocol import (
    F_CREATE,
    F_CREATED,
    F_DESTROY,
    F_PADDING,
    F_RELAY,
    R_BEGIN,
    R_BEGIN_FAILED,
    R_CONNECTED,
    R_DATA,
    R_DROP,
    R_END,
    R_EXTEND,
    R_EXTENDED,
    RELAY_DATA_LEN,
    build_relay_cell,
    encode_begin,
    encode_extend,
    encode_frame,
    padding_frame,
    parse_relay_cell,
    read_frame,
    write_frame,
)

log = logging.getLogger("mixnet.client")


class ClientHop:
    """Client-side view of one hop: the two directional ciphers."""

    def __init__(self, info: NodeInfo, keys: HopKeys):
        self.info = info
        self.fwd = DirectionalCipher(keys.forward)
        self.back = DirectionalCipher(keys.backward)


class ClientStream:
    def __init__(self, stream_id: int):
        self.stream_id = stream_id
        self.connected: asyncio.Future = asyncio.get_running_loop().create_future()
        self.app_writer: asyncio.StreamWriter | None = None
        self.closed = False


class Circuit:
    """One onion circuit, owned by the client."""

    def __init__(self, reader, writer, circ_id: int):
        self.reader = reader
        self.writer = writer
        self.circ_id = circ_id
        self.hops: list[ClientHop] = []
        self.streams: dict[int, ClientStream] = {}
        self._next_stream_id = 1
        self._reader_task: asyncio.Task | None = None
        self._cover_task: asyncio.Task | None = None
        self.closed = False

    # -- onion wrap / unwrap ------------------------------------------------- #
    def _wrap_forward(self, cell: bytes) -> bytes:
        data = cell
        for hop in reversed(self.hops):  # innermost = exit
            data = hop.fwd.encrypt(data)
        return data

    def _unwrap_backward(self, ct: bytes) -> bytes:
        data = ct
        for hop in self.hops:  # peel entry first
            data = hop.back.decrypt(data)
        return data

    async def send_forward(self, cell: bytes) -> None:
        ct = self._wrap_forward(cell)  # no await before the write -> ordered
        self.writer.write(encode_frame(self.circ_id, F_RELAY, ct))
        with contextlib.suppress(Exception):
            await self.writer.drain()

    # -- circuit construction ------------------------------------------------ #
    async def _read_link_frame(self):
        """Read the next non-padding link frame during setup."""
        while True:
            frame = await read_frame(self.reader)
            if frame is None:
                return None
            if frame.ftype == F_PADDING:
                continue
            return frame

    async def create_first_hop(self, info: NodeInfo) -> None:
        eph_pub, keys = client_handshake(info.public_key)
        await write_frame(self.writer, self.circ_id, F_CREATE, eph_pub)
        frame = await self._read_link_frame()
        if frame is None or frame.ftype != F_CREATED:
            raise ConnectionError(f"no CREATED from {info.name}")
        if frame.body != keys.auth:
            raise ConnectionError(f"{info.name} failed authentication")
        self.hops.append(ClientHop(info, keys))
        log.info("circuit %08x: hop 1 = %s established", self.circ_id, info.name)

    async def extend(self, info: NodeInfo) -> None:
        eph_pub, keys = client_handshake(info.public_key)
        extend_cell = build_relay_cell(0, R_EXTEND, encode_extend(info.host, info.port, eph_pub))
        # Encrypt with the layers of the already-established hops only, so the
        # cell is processed by the *current* last hop.
        data = extend_cell
        for hop in reversed(self.hops):
            data = hop.fwd.encrypt(data)
        self.writer.write(encode_frame(self.circ_id, F_RELAY, data))
        await self.writer.drain()

        frame = await self._read_link_frame()
        if frame is None or frame.ftype != F_RELAY:
            raise ConnectionError(f"no EXTENDED while adding {info.name}")
        plain = self._unwrap_backward(frame.body)
        _sid, cmd, auth = parse_relay_cell(plain)
        if cmd != R_EXTENDED or auth != keys.auth:
            raise ConnectionError(f"{info.name} failed authentication during extend")
        self.hops.append(ClientHop(info, keys))
        log.info("circuit %08x: hop %d = %s established", self.circ_id, len(self.hops), info.name)

    # -- streams ------------------------------------------------------------- #
    def _alloc_stream_id(self) -> int:
        sid = self._next_stream_id
        self._next_stream_id = self._next_stream_id % 0xFFFF + 1
        return sid

    async def open_stream(self, host: str, port: int, timeout: float = 30.0) -> ClientStream:
        stream = ClientStream(self._alloc_stream_id())
        self.streams[stream.stream_id] = stream
        await self.send_forward(build_relay_cell(stream.stream_id, R_BEGIN, encode_begin(host, port)))
        try:
            ok = await asyncio.wait_for(stream.connected, timeout)
        except asyncio.TimeoutError as exc:
            self.streams.pop(stream.stream_id, None)
            raise ConnectionError(f"stream to {host}:{port} timed out") from exc
        if not ok:
            self.streams.pop(stream.stream_id, None)
            raise ConnectionError(f"exit could not connect to {host}:{port}")
        return stream

    async def send_stream_data(self, stream_id: int, data: bytes) -> None:
        for i in range(0, len(data), RELAY_DATA_LEN):
            await self.send_forward(build_relay_cell(stream_id, R_DATA, data[i : i + RELAY_DATA_LEN]))

    async def end_stream(self, stream_id: int) -> None:
        stream = self.streams.pop(stream_id, None)
        if stream is None:
            return
        with contextlib.suppress(Exception):
            await self.send_forward(build_relay_cell(stream_id, R_END))

    # -- background loops ---------------------------------------------------- #
    def start(self, cover_interval_mean: float = 0.0) -> None:
        self._reader_task = asyncio.create_task(self._read_loop())
        if cover_interval_mean > 0:
            self._cover_task = asyncio.create_task(self._cover_loop(cover_interval_mean))

    async def _read_loop(self) -> None:
        try:
            while True:
                frame = await read_frame(self.reader)
                if frame is None:
                    break
                if frame.ftype == F_PADDING:
                    continue
                if frame.ftype == F_DESTROY:
                    break
                if frame.ftype != F_RELAY:
                    continue
                plain = self._unwrap_backward(frame.body)
                stream_id, cmd, data = parse_relay_cell(plain)
                await self._handle_backward(stream_id, cmd, data)
        finally:
            await self.close()

    async def _handle_backward(self, stream_id: int, cmd: int, data: bytes) -> None:
        stream = self.streams.get(stream_id)
        if cmd == R_CONNECTED:
            if stream and not stream.connected.done():
                stream.connected.set_result(True)
        elif cmd == R_BEGIN_FAILED:
            if stream and not stream.connected.done():
                stream.connected.set_result(False)
        elif cmd == R_DATA:
            if stream and stream.app_writer is not None:
                try:
                    stream.app_writer.write(data)
                    await stream.app_writer.drain()
                except OSError:
                    await self.end_stream(stream_id)
        elif cmd == R_END:
            if stream and stream.app_writer is not None:
                with contextlib.suppress(Exception):
                    stream.app_writer.close()
            self.streams.pop(stream_id, None)
        elif cmd == R_DROP:
            pass

    async def _cover_loop(self, interval_mean: float) -> None:
        try:
            while True:
                await asyncio.sleep(random.expovariate(1.0 / interval_mean))
                await self.send_forward(build_relay_cell(0, R_DROP))
        except (asyncio.CancelledError, OSError):
            pass

    async def close(self) -> None:
        if self.closed:
            return
        self.closed = True
        if self._cover_task:
            self._cover_task.cancel()
        for stream in list(self.streams.values()):
            if stream.app_writer:
                with contextlib.suppress(Exception):
                    stream.app_writer.close()
        self.streams.clear()
        with contextlib.suppress(Exception):
            self.writer.close()


class MixClient:
    def __init__(
        self,
        directory: Directory,
        path_length: int = 3,
        listen_host: str = "127.0.0.1",
        listen_port: int = 1080,
        client_cover_interval: float = 0.0,
    ):
        self.directory = directory
        self.path_length = path_length
        self.listen_host = listen_host
        self.listen_port = listen_port
        self.client_cover_interval = client_cover_interval
        self.circuit: Circuit | None = None

    # -- circuit ------------------------------------------------------------- #
    def _choose_path(self, names: list[str] | None) -> list[NodeInfo]:
        if names:
            return [self.directory.by_name(n) for n in names]
        if len(self.directory.nodes) < self.path_length:
            raise ValueError(
                f"need at least {self.path_length} nodes, directory has {len(self.directory.nodes)}"
            )
        return random.sample(self.directory.nodes, self.path_length)

    async def build_circuit(self, names: list[str] | None = None) -> Circuit:
        path = self._choose_path(names)
        entry = path[0]
        reader, writer = await asyncio.open_connection(entry.host, entry.port)
        circuit = Circuit(reader, writer, random.getrandbits(32))
        await circuit.create_first_hop(entry)
        for info in path[1:]:
            await circuit.extend(info)
        circuit.start(cover_interval_mean=self.client_cover_interval)
        log.info(
            "circuit %08x ready: %s",
            circuit.circ_id,
            " -> ".join(h.info.name for h in circuit.hops),
        )
        self.circuit = circuit
        return circuit

    # -- SOCKS5 -------------------------------------------------------------- #
    async def _handle_socks(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            dest = await self._socks_handshake(reader, writer)
            if dest is None:
                writer.close()
                return
            host, port = dest
            if self.circuit is None or self.circuit.closed:
                await self.build_circuit()
            try:
                stream = await self.circuit.open_stream(host, port)
            except ConnectionError as exc:
                log.info("SOCKS connect to %s:%d failed: %s", host, port, exc)
                writer.write(b"\x05\x01\x00\x01\x00\x00\x00\x00\x00\x00")
                await writer.drain()
                writer.close()
                return
            stream.app_writer = writer
            # success reply
            writer.write(b"\x05\x00\x00\x01\x00\x00\x00\x00\x00\x00")
            await writer.drain()
            await self._pump_app_to_circuit(stream, reader)
        except (asyncio.IncompleteReadError, ConnectionResetError, OSError):
            with contextlib.suppress(Exception):
                writer.close()

    async def _socks_handshake(self, reader, writer) -> tuple[str, int] | None:
        ver = await reader.readexactly(1)
        if ver != b"\x05":
            return None
        nmethods = (await reader.readexactly(1))[0]
        await reader.readexactly(nmethods)
        writer.write(b"\x05\x00")  # no authentication
        await writer.drain()

        header = await reader.readexactly(4)
        ver, cmd, _rsv, atyp = header
        if ver != 5 or cmd != 1:  # only CONNECT is supported
            writer.write(b"\x05\x07\x00\x01\x00\x00\x00\x00\x00\x00")
            await writer.drain()
            return None
        if atyp == 1:
            host = socket.inet_ntoa(await reader.readexactly(4))
        elif atyp == 3:
            hlen = (await reader.readexactly(1))[0]
            host = (await reader.readexactly(hlen)).decode()
        elif atyp == 4:
            host = str(ipaddress.IPv6Address(await reader.readexactly(16)))
        else:
            return None
        port = struct.unpack("!H", await reader.readexactly(2))[0]
        return host, port

    async def _pump_app_to_circuit(self, stream: ClientStream, reader: asyncio.StreamReader) -> None:
        try:
            while True:
                data = await reader.read(RELAY_DATA_LEN)
                if not data:
                    break
                await self.circuit.send_stream_data(stream.stream_id, data)
        finally:
            await self.circuit.end_stream(stream.stream_id)

    async def run(self) -> None:
        if self.circuit is None:
            await self.build_circuit()
        server = await asyncio.start_server(self._handle_socks, self.listen_host, self.listen_port)
        addr = ", ".join(str(s.getsockname()) for s in server.sockets)
        log.info("SOCKS5 proxy listening on %s", addr)
        async with server:
            await server.serve_forever()
