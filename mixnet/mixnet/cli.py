"""Command line interface: ``python -m mixnet <command>``.

Commands
--------
gen-topology   Generate N node key files plus a directory.json for testing.
keygen         Generate a single node config file.
node           Run one mix node from a node config file.
client         Run the local SOCKS5 client against a directory.
demo           Run a self-contained in-process end-to-end test.
"""

from __future__ import annotations

import argparse
import asyncio
import logging
from pathlib import Path

from .client import MixClient
from .directory import Directory, NodeConfig, NodeInfo, generate_node
from .node import MixNode


def _setup_logging(verbose: bool) -> None:
    logging.basicConfig(
        level=logging.DEBUG if verbose else logging.INFO,
        format="%(asctime)s %(name)s %(levelname)s %(message)s",
        datefmt="%H:%M:%S",
    )


# --------------------------------------------------------------------------- #
def cmd_gen_topology(args: argparse.Namespace) -> None:
    out = Path(args.out_dir)
    out.mkdir(parents=True, exist_ok=True)
    nodes: list[NodeInfo] = []
    for i in range(args.count):
        name = f"node{i + 1}"
        cfg = generate_node(name, args.host, args.base_port + i)
        cfg.save(out / f"{name}.json")
        nodes.append(NodeInfo(name=name, host=args.host, port=cfg.port, public_key=cfg.public_key))
    Directory(nodes=nodes).save(out / "directory.json")
    print(f"Wrote {args.count} node configs and directory.json to {out}/")
    print("Start the nodes, then run the client, e.g.:")
    for i in range(args.count):
        print(f"  python -m mixnet node --config {out}/node{i + 1}.json &")
    print(f"  python -m mixnet client --directory {out}/directory.json")


def cmd_keygen(args: argparse.Namespace) -> None:
    cfg = generate_node(args.name, args.host, args.port)
    cfg.save(args.out)
    print(f"Wrote node config to {args.out}")
    print(f"Public key: {cfg.public_key.hex()}")


def cmd_node(args: argparse.Namespace) -> None:
    cfg = NodeConfig.load(args.config)
    node = MixNode(
        cfg,
        mix_delay_mean=args.mix_delay,
        cover_enabled=not args.no_cover,
        cover_interval_mean=args.cover_interval,
    )
    try:
        asyncio.run(node.run_forever())
    except KeyboardInterrupt:
        pass


def cmd_client(args: argparse.Namespace) -> None:
    directory = Directory.load(args.directory)
    names = args.path.split(",") if args.path else None
    listen_host, _, listen_port = args.listen.rpartition(":")
    client = MixClient(
        directory,
        path_length=args.hops,
        listen_host=listen_host or "127.0.0.1",
        listen_port=int(listen_port),
        client_cover_interval=args.cover_interval,
    )

    async def _run() -> None:
        await client.build_circuit(names)
        await client.run()

    try:
        asyncio.run(_run())
    except KeyboardInterrupt:
        pass


def cmd_demo(args: argparse.Namespace) -> None:
    from .demo import run_demo

    ok = asyncio.run(run_demo(hops=args.hops, mix_delay=args.mix_delay))
    raise SystemExit(0 if ok else 1)


# --------------------------------------------------------------------------- #
def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="mixnet", description=__doc__)
    p.add_argument("-v", "--verbose", action="store_true", help="debug logging")
    sub = p.add_subparsers(dest="command", required=True)

    g = sub.add_parser("gen-topology", help="generate node configs + directory for testing")
    g.add_argument("--count", type=int, default=3)
    g.add_argument("--host", default="127.0.0.1")
    g.add_argument("--base-port", type=int, default=9001)
    g.add_argument("--out-dir", default="topology")
    g.set_defaults(func=cmd_gen_topology)

    k = sub.add_parser("keygen", help="generate a single node config")
    k.add_argument("--name", required=True)
    k.add_argument("--host", default="0.0.0.0")
    k.add_argument("--port", type=int, required=True)
    k.add_argument("--out", required=True)
    k.set_defaults(func=cmd_keygen)

    n = sub.add_parser("node", help="run a mix node")
    n.add_argument("--config", required=True)
    n.add_argument("--mix-delay", type=float, default=0.005, help="mean mixing delay (s)")
    n.add_argument("--cover-interval", type=float, default=2.0, help="mean cover-traffic gap (s)")
    n.add_argument("--no-cover", action="store_true", help="disable link cover traffic")
    n.set_defaults(func=cmd_node)

    c = sub.add_parser("client", help="run the SOCKS5 client")
    c.add_argument("--directory", required=True)
    c.add_argument("--listen", default="127.0.0.1:1080")
    c.add_argument("--hops", type=int, default=3, help="path length for random paths")
    c.add_argument("--path", default="", help="comma-separated node names for a fixed path")
    c.add_argument("--cover-interval", type=float, default=0.0, help="end-to-end DROP cover gap (s); 0 = off")
    c.set_defaults(func=cmd_client)

    d = sub.add_parser("demo", help="self-contained end-to-end test")
    d.add_argument("--hops", type=int, default=3)
    d.add_argument("--mix-delay", type=float, default=0.002)
    d.set_defaults(func=cmd_demo)

    return p


def main(argv: list[str] | None = None) -> None:
    parser = build_parser()
    args = parser.parse_args(argv)
    _setup_logging(args.verbose)
    args.func(args)


if __name__ == "__main__":
    main()
