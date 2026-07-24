#!/usr/bin/env python3
"""Run the test suite without requiring pytest.

Usage: python run_tests.py
"""

from __future__ import annotations

import logging
import sys
import traceback

logging.disable(logging.CRITICAL)  # keep node/client logs out of the test output

from tests import test_crypto, test_endtoend  # noqa: E402


def run_module(module) -> tuple[int, int]:
    passed = failed = 0
    for name in sorted(dir(module)):
        if not name.startswith("test_"):
            continue
        fn = getattr(module, name)
        if not callable(fn):
            continue
        try:
            fn()
        except Exception:  # noqa: BLE001
            failed += 1
            print(f"FAIL  {module.__name__}.{name}")
            traceback.print_exc()
        else:
            passed += 1
            print(f"ok    {module.__name__}.{name}")
    return passed, failed


def main() -> int:
    total_passed = total_failed = 0
    for module in (test_crypto, test_endtoend):
        p, f = run_module(module)
        total_passed += p
        total_failed += f
    print(f"\n{total_passed} passed, {total_failed} failed")
    return 1 if total_failed else 0


if __name__ == "__main__":
    sys.exit(main())
