"""End-to-end integration tests (run under pytest or standalone)."""

from __future__ import annotations

import asyncio

from mixnet.demo import run_demo


def test_end_to_end_three_hops():
    assert asyncio.run(run_demo(hops=3, mix_delay=0.001)) is True


def test_end_to_end_two_hops():
    assert asyncio.run(run_demo(hops=2, mix_delay=0.0)) is True


def test_end_to_end_five_hops():
    assert asyncio.run(run_demo(hops=5, mix_delay=0.001)) is True


if __name__ == "__main__":
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            print(f"ok  {name}")
    print("all end-to-end tests passed")
