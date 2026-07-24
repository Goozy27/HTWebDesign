"""A single mix node.

A node accepts link connections from clients or from other nodes.  For every
circuit it holds one AEAD layer.  On a *forward* cell (coming from the client
side) it removes its layer and either passes the result to the next hop or, if
it is currently the last hop, interprets the relay command.  On a *backward*
cell (coming from the exit side, or produced locally) it adds its layer and
sends the result toward the client.

Mixnet-flavoured behaviour on top of plain onion routing:

* every cell is held for a small random (exponential) delay before being
  forwarded, so per-circuit timing is decorrelated when several circuits share a
  node;
* each link is filled with fixed-size PADDING cover traffic at random intervals,
  so an observer cannot tell whether a link is idle or busy.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import random

from .crypto import DirectionalCipher, node_handshake
from .directory import NodeConfig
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
    Frame,
    build_relay_cell,
    decode_begin,
    decode_extend,
    encode_frame,
    padding_frame,
    parse_relay_cell,
    read_frame,
    write_frame,
)

log = logging.getLogger("mixnet.node")


class ExitStream:
    """A live TCP connection from the exit node to a real destination."""

    def __init__(self, stream_id: int, reader, writer):
        self.stream_id = stream_id
        self.reader = reader
        self.writer = writer
        self.pump_task: asyncio.Task | None = None


class Circuit:
    """Per-circuit state held by one node."""

    def __init__(self, node: "MixNode", up_writer, up_circ_id: int, keys):
        self.node = node
        self.up_writer = up_writer
        self.up_circ_id = up_circ_id
        self.fwd = DirectionalCipher(keys.forward)
        self.back = DirectionalCipher(keys.backward)

        # Downstream link (set once the circuit is extended past this node).
        self.down_reader: asyncio.StreamReader | None = None
        self.down_writer: asyncio.StreamWriter | None = None
        self.down_circ_id: int | None = None
        self.down_task: asyncio.Task | None = None
        self.cover_task: asyncio.Task | None = None

        # Exit streams (used only while this node is the last hop).
        self.streams: dict[int, ExitStream] = {}
        self.closed = False

    # -- backward: add our layer and push toward the client ------------------ #
    async def send_back(self, inner: bytes) -> None:
        """`inner` is a plaintext relay cell we produced, or ciphertext from the
        next hop.  Either way we wrap it in one backward layer and send up."""
        if self.closed:
            return
        ct = self.back.encrypt(inner)  # no await between encrypt and write:
        self.up_writer.write(encode_frame(self.up_circ_id, F_RELAY, ct))
        with contextlib.suppress(Exception):
            await self.up_writer.drain()

    # -- forward: a cell arrived from the client side ------------------------ #
    async def on_forward(self, ciphertext: bytes) -> None:
        await self.node.mix_delay()
        try:
            plain = self.fwd.decrypt(ciphertext)
        except Exception:
            log.warning("circuit %d: failed to decrypt forward cell", self.up_circ_id)
            return

        if self.down_writer is not None:
            # We are a middle hop: pass the peeled onion to the next node.
            self.down_writer.write(
                encode_frame(self.down_circ_id, F_RELAY, plain)
            )
            with contextlib.suppress(Exception):
                await self.down_writer.drain()
            return

        # We are currently the last hop: interpret the relay command.
        stream_id, cmd, data = parse_relay_cell(plain)
        if cmd == R_EXTEND:
            await self._handle_extend(data)
        elif cmd == R_BEGIN:
            await self._handle_begin(stream_id, data)
        elif cmd == R_DATA:
            await self._handle_data(stream_id, data)
        elif cmd == R_END:
            await self._handle_end(stream_id)
        elif cmd == R_DROP:
            pass  # cover traffic, silently discarded
        else:
            log.debug("circuit %d: unknown relay cmd %d", self.up_circ_id, cmd)

    # -- EXTEND: build the link to the next node ----------------------------- #
    async def _handle_extend(self, data: bytes) -> None:
        host, port, eph_pub = decode_extend(data)
        try:
            reader, writer = await asyncio.open_connection(host, port)
        except OSError as exc:
            log.warning("extend to %s:%d failed: %s", host, port, exc)
            return
        down_circ_id = random.getrandbits(32)
        await write_frame(writer, down_circ_id, F_CREATE, eph_pub)

        frame = await read_frame(reader)
        if frame is None or frame.ftype != F_CREATED:
            log.warning("extend to %s:%d got no CREATED", host, port)
            writer.close()
            return

        self.down_reader = reader
        self.down_writer = writer
        self.down_circ_id = down_circ_id
        self.down_task = asyncio.create_task(self._pump_downstream())
        if self.node.cover_enabled:
            self.cover_task = asyncio.create_task(
                self.node.cover_link(writer, down_circ_id)
            )

        # Echo the next node's auth tag back to the client.
        await self.send_back(build_relay_cell(0, R_EXTENDED, frame.body))

    async def _pump_downstream(self) -> None:
        """Read backward frames from the next node and relay them upward."""
        try:
            while True:
                frame = await read_frame(self.down_reader)
                if frame is None:
                    break
                if frame.ftype == F_RELAY:
                    await self.send_back(frame.body)  # add one more layer
                elif frame.ftype == F_PADDING:
                    continue
                elif frame.ftype == F_DESTROY:
                    break
        finally:
            await self.close()

    # -- exit behaviour (last hop with no downstream) ------------------------ #
    async def _handle_begin(self, stream_id: int, data: bytes) -> None:
        host, port = decode_begin(data)
        try:
            reader, writer = await asyncio.open_connection(host, port)
        except OSError as exc:
            log.info("exit: connect to %s:%d failed: %s", host, port, exc)
            await self.send_back(build_relay_cell(stream_id, R_BEGIN_FAILED))
            return
        stream = ExitStream(stream_id, reader, writer)
        self.streams[stream_id] = stream
        await self.send_back(build_relay_cell(stream_id, R_CONNECTED))
        stream.pump_task = asyncio.create_task(self._pump_exit_stream(stream))

    async def _pump_exit_stream(self, stream: ExitStream) -> None:
        """Read from the real destination and send DATA cells back."""
        try:
            while True:
                chunk = await stream.reader.read(RELAY_DATA_LEN)
                if not chunk:
                    break
                await self.send_back(build_relay_cell(stream.stream_id, R_DATA, chunk))
        except OSError:
            pass
        finally:
            with contextlib.suppress(Exception):
                await self.send_back(build_relay_cell(stream.stream_id, R_END))
            self.streams.pop(stream.stream_id, None)
            with contextlib.suppress(Exception):
                stream.writer.close()

    async def _handle_data(self, stream_id: int, data: bytes) -> None:
        stream = self.streams.get(stream_id)
        if stream is None:
            return
        try:
            stream.writer.write(data)
            await stream.writer.drain()
        except OSError:
            await self._handle_end(stream_id)

    async def _handle_end(self, stream_id: int) -> None:
        stream = self.streams.pop(stream_id, None)
        if stream is None:
            return
        if stream.pump_task:
            stream.pump_task.cancel()
        with contextlib.suppress(Exception):
            stream.writer.close()

    async def close(self) -> None:
        if self.closed:
            return
        self.closed = True
        for task in (self.down_task, self.cover_task):
            if task:
                task.cancel()
        for stream in list(self.streams.values()):
            if stream.pump_task:
                stream.pump_task.cancel()
            with contextlib.suppress(Exception):
                stream.writer.close()
        self.streams.clear()
        if self.down_writer:
            with contextlib.suppress(Exception):
                self.down_writer.close()


class MixNode:
    def __init__(
        self,
        config: NodeConfig,
        mix_delay_mean: float = 0.005,
        cover_enabled: bool = True,
        cover_interval_mean: float = 2.0,
    ):
        self.config = config
        self.mix_delay_mean = mix_delay_mean
        self.cover_enabled = cover_enabled
        self.cover_interval_mean = cover_interval_mean

    async def mix_delay(self) -> None:
        if self.mix_delay_mean > 0:
            await asyncio.sleep(random.expovariate(1.0 / self.mix_delay_mean))

    async def cover_link(self, writer: asyncio.StreamWriter, circ_id: int) -> None:
        """Emit fixed-size PADDING frames on a link at random intervals."""
        try:
            while True:
                await asyncio.sleep(random.expovariate(1.0 / self.cover_interval_mean))
                writer.write(padding_frame(circ_id))
                with contextlib.suppress(Exception):
                    await writer.drain()
        except (asyncio.CancelledError, OSError):
            pass

    async def _handle_connection(self, reader, writer) -> None:
        peer = writer.get_extra_info("peername")
        log.debug("node %s: connection from %s", self.config.name, peer)
        circuits: dict[int, Circuit] = {}
        cover_task: asyncio.Task | None = None
        if self.cover_enabled:
            cover_task = asyncio.create_task(self.cover_link(writer, 0))
        try:
            while True:
                frame = await read_frame(reader)
                if frame is None:
                    break
                await self._dispatch(frame, writer, circuits)
        except (asyncio.IncompleteReadError, ConnectionResetError):
            pass
        finally:
            if cover_task:
                cover_task.cancel()
            for circ in circuits.values():
                await circ.close()
            with contextlib.suppress(Exception):
                writer.close()

    async def _dispatch(self, frame: Frame, writer, circuits: dict[int, Circuit]) -> None:
        if frame.ftype == F_CREATE:
            keys = node_handshake(self.config.private_key, frame.body)
            circuits[frame.circ_id] = Circuit(self, writer, frame.circ_id, keys)
            await write_frame(writer, frame.circ_id, F_CREATED, keys.auth)
        elif frame.ftype == F_RELAY:
            circ = circuits.get(frame.circ_id)
            if circ is not None:
                await circ.on_forward(frame.body)
        elif frame.ftype == F_DESTROY:
            circ = circuits.pop(frame.circ_id, None)
            if circ is not None:
                await circ.close()
        elif frame.ftype == F_PADDING:
            pass  # cover traffic

    async def serve(self) -> asyncio.AbstractServer:
        server = await asyncio.start_server(
            self._handle_connection, self.config.host, self.config.port
        )
        addr = ", ".join(str(s.getsockname()) for s in server.sockets)
        log.info("mix node %s listening on %s", self.config.name, addr)
        return server

    async def run_forever(self) -> None:
        server = await self.serve()
        async with server:
            await server.serve_forever()
