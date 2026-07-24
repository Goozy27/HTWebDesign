"""Command line interface: ``python -m mixnet <command>``.

Commands
--------
gen-topology     Generate N node key files plus a directory.json for testing.
keygen           Generate one node's private config + a public info file.
make-directory   Merge public node info files into a directory.json.
check-directory  Probe every node in a directory (reachability + key match).
node             Run one mix node from a node config file.
client           Run the local SOCKS5 client against a directory.
demo             Run a self-contained in-process end-to-end test.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
from pathlib import Path

from .admin import check_directory
from .client import MixClient
from .directory import Directory, NodeConfig, NodeInfo, generate_node
from .node import MixNode


def _setup_logging(verbose: bool) -> None:
    logging.basicConfig(
        level=logging.DEBUG if verbose else logging.INFO,
        format="%(asctime)s %(name)s %(levelname)s %(message)s",
        datefmt="%H:%M:%S",
    )


def _split_hostport(value: str, default_host: str = "0.0.0.0") -> tuple[str, int]:
    host, sep, port = value.rpartition(":")
    if not sep:
        raise ValueError(f"expected host:port, got {value!r}")
    return (host or default_host), int(port)


# --------------------------------------------------------------------------- #
def cmd_gen_topology(args: argparse.Namespace) -> None:
    out = Path(args.out_dir)
    out.mkdir(parents=True, exist_ok=True)
    nodes: list[NodeInfo] = []
    for i in range(args.count):
        name = f"node{i + 1}"
        cfg = generate_node(name, args.host, args.base_port + i)
        cfg.save(out / f"{name}.json")
        nodes.append(cfg.public_info())
    Directory(nodes=nodes).save(out / "directory.json")
    print(f"Wrote {args.count} node configs and directory.json to {out}/")
    print("Start the nodes, then run the client, e.g.:")
    for i in range(args.count):
        print(f"  python -m mixnet node --config {out}/node{i + 1}.json &")
    print(f"  python -m mixnet client --directory {out}/directory.json")


def cmd_keygen(args: argparse.Namespace) -> None:
    listen_host, listen_port = _split_hostport(args.listen)
    if args.advertise:
        if ":" in args.advertise:
            adv_host, adv_port = _split_hostport(args.advertise)
        else:
            adv_host, adv_port = args.advertise, listen_port
    else:
        adv_host, adv_port = listen_host, listen_port

    cfg = generate_node(args.name, listen_host, listen_port, adv_host, adv_port)
    cfg.save(args.out)
    info = cfg.public_info()
    print(f"Wrote PRIVATE node config to {args.out}  (keep this on the server, chmod 600)")
    if args.pub_out:
        Path(args.pub_out).write_text(json.dumps(info.to_json(), indent=2))
        print(f"Wrote PUBLIC node info to  {args.pub_out}  (share this to build the directory)")
    print(f"  name:       {info.name}")
    print(f"  advertise:  {info.host}:{info.port}")
    print(f"  public key: {info.public_key.hex()}")
    if info.host in {"0.0.0.0", "127.0.0.1", "localhost", "::"}:
        print(
            "  WARNING: advertise address is not publicly reachable; pass "
            "--advertise <public-ip>:<port> for a real deployment."
        )


def cmd_make_directory(args: argparse.Namespace) -> None:
    nodes: list[NodeInfo] = []
    for path in args.pubs:
        nodes.append(NodeInfo.from_json(json.loads(Path(path).read_text())))
    Directory(nodes=nodes).save(args.out)
    print(f"Wrote directory with {len(nodes)} nodes to {args.out}:")
    for n in nodes:
        print(f"  {n.name:<16} {n.host}:{n.port}")
    if len(nodes) < 3:
        print("NOTE: a meaningful path needs at least 3 independent nodes.")


def cmd_check_directory(args: argparse.Namespace) -> None:
    directory = Directory.load(args.directory)
    print(f"Probing {len(directory.nodes)} nodes from {args.directory} ...")
    ok = asyncio.run(check_directory(directory, timeout=args.timeout))
    print("All nodes reachable and authenticated." if ok else "Some nodes FAILED.")
    raise SystemExit(0 if ok else 1)


def cmd_node(args: argparse.Namespace) -> None:
    cfg = NodeConfig.load(args.config)
    if args.listen:
        cfg.host, cfg.port = _split_hostport(args.listen)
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

    k = sub.add_parser("keygen", help="generate one node's private config + public info")
    k.add_argument("--name", required=True)
    k.add_argument("--listen", default="0.0.0.0:9001", help="bind address host:port")
    k.add_argument("--advertise", default="", help="public address host[:port] for the directory")
    k.add_argument("--out", required=True, help="path for the PRIVATE node config")
    k.add_argument("--pub-out", default="", help="path for the PUBLIC node info (to share)")
    k.set_defaults(func=cmd_keygen)

    m = sub.add_parser("make-directory", help="merge public node info files into a directory")
    m.add_argument("pubs", nargs="+", help="public node info JSON files")
    m.add_argument("--out", default="directory.json")
    m.set_defaults(func=cmd_make_directory)

    cd = sub.add_parser("check-directory", help="probe every node (reachability + key match)")
    cd.add_argument("--directory", required=True)
    cd.add_argument("--timeout", type=float, default=5.0)
    cd.set_defaults(func=cmd_check_directory)

    n = sub.add_parser("node", help="run a mix node")
    n.add_argument("--config", required=True)
    n.add_argument("--listen", default="", help="override bind address host:port")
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
