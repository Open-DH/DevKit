#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 OpenDH Contributors
# SPDX-License-Identifier: Apache-2.0
"""Run the tests that need no firmware and print exactly what ran.

    python3 tests/run.py                 the host tests
    python3 tests/run.py --sdk           also compile with the installed SDK
    python3 tests/run.py --strict        a skipped test is a failure
    python3 tests/run.py --list          the test names only

The emulator's own suites need your firmware images: genesisctl emulator test.
"""
import argparse
import os
import sys
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [os.path.dirname(HERE), HERE]
HOST = ["test_cli", "test_emulator", "test_sdk", "test_cpc200_sim", "test_suites", "test_micom_model",
        "test_update"]
SDK = ["test_build", "test_project"]


def flatten(suite):
    for t in suite:
        if isinstance(t, unittest.TestSuite):
            yield from flatten(t)
        else:
            yield t


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--sdk", action="store_true")
    ap.add_argument("--strict", action="store_true")
    ap.add_argument("--list", action="store_true")
    a = ap.parse_args()
    names = HOST + (SDK if a.sdk else [])
    suite = unittest.defaultTestLoader.loadTestsFromNames(names)
    tests = list(flatten(suite))
    if a.list:
        print("\n".join(t.id() for t in tests))
        return 0
    start = time.time()
    res = unittest.TextTestRunner(verbosity=2).run(suite)
    bad = len(res.failures) + len(res.errors)
    print("\nfound %d, passed %d, failed %d, skipped %d, %.1f s" % (
        len(tests), res.testsRun - bad - len(res.skipped), bad, len(res.skipped), time.time() - start))
    for t, why in res.skipped:
        print("skipped %s: %s" % (t.id(), why))
    if not a.sdk:
        print("not run: test_build, test_project (add --sdk after `genesisctl sdk setup`)")
    print("not run: the emulator suites (`genesisctl emulator test`; they need firmware images)")
    ok = tests and res.testsRun == len(tests) and not bad and not (a.strict and res.skipped)
    print("PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
