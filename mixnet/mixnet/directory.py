"""Directory of mix nodes and on-disk configuration.

The directory is the list of nodes a client may route through: for each node its
network address plus its long-term X25519 *public* key.  In a real deployment
this list would be signed and gossiped; here it is a plain JSON file you
distribute to the client.  Node private keys live in a separate file that never
leaves the machine running that node.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

from .crypto import generate_identity, public_from_private


@dataclass(frozen=True)
class NodeInfo:
    name: str
    host: str
    port: int
    public_key: bytes  # 32-byte raw X25519 public key

    def to_json(self) -> dict:
        return {
            "name": self.name,
            "host": self.host,
            "port": self.port,
            "public_key": self.public_key.hex(),
        }

    @staticmethod
    def from_json(obj: dict) -> "NodeInfo":
        return NodeInfo(
            name=obj["name"],
            host=obj["host"],
            port=int(obj["port"]),
            public_key=bytes.fromhex(obj["public_key"]),
        )


@dataclass
class Directory:
    nodes: list[NodeInfo]

    def by_name(self, name: str) -> NodeInfo:
        for node in self.nodes:
            if node.name == name:
                return node
        raise KeyError(name)

    def save(self, path: str | Path) -> None:
        Path(path).write_text(
            json.dumps({"nodes": [n.to_json() for n in self.nodes]}, indent=2)
        )

    @staticmethod
    def load(path: str | Path) -> "Directory":
        obj = json.loads(Path(path).read_text())
        return Directory(nodes=[NodeInfo.from_json(n) for n in obj["nodes"]])


@dataclass
class NodeConfig:
    """Everything a running mix node needs: its identity and where to listen."""

    name: str
    host: str
    port: int
    private_key: bytes

    @property
    def public_key(self) -> bytes:
        return public_from_private(self.private_key)

    def to_json(self) -> dict:
        return {
            "name": self.name,
            "host": self.host,
            "port": self.port,
            "private_key": self.private_key.hex(),
        }

    def save(self, path: str | Path) -> None:
        p = Path(path)
        p.write_text(json.dumps(self.to_json(), indent=2))
        try:  # best-effort: keep the private key readable only by its owner
            p.chmod(0o600)
        except OSError:
            pass

    @staticmethod
    def load(path: str | Path) -> "NodeConfig":
        obj = json.loads(Path(path).read_text())
        return NodeConfig(
            name=obj["name"],
            host=obj["host"],
            port=int(obj["port"]),
            private_key=bytes.fromhex(obj["private_key"]),
        )


def generate_node(name: str, host: str, port: int) -> NodeConfig:
    private_key, _ = generate_identity()
    return NodeConfig(name=name, host=host, port=port, private_key=private_key)
