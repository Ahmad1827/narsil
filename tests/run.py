"""Runs every test, each class in its own process and a few at a time:

    python -m tests.run
"""
import subprocess
import sys
import unittest
from concurrent.futures import ThreadPoolExecutor

SLOW = ("tests.test_player", "tests.test_app")      # these play video in real time, so split them up


def groups():
    names = {}
    stack = [unittest.defaultTestLoader.discover("tests", top_level_dir=".")]
    while stack:
        t = stack.pop()
        if isinstance(t, unittest.TestSuite):
            stack.extend(t)
        else:
            module = t.id().split(".")[:2]
            names.setdefault(t.id() if ".".join(module) in SLOW else ".".join(module), None)
    return sorted(names)


# A test that hangs says where, and ends. Leaving at once afterwards avoids Qt's occasional crash
# on Linux while Python takes it apart, which says nothing about the test.
START = """
import faulthandler, os, sys, unittest
faulthandler.enable()
faulthandler.dump_traceback_later(40, exit=True)
result = unittest.main(module=None, argv=["tests", sys.argv[1]], exit=False).result
sys.stderr.flush()
os._exit(not result.wasSuccessful())
"""


def run(name):
    r = subprocess.run([sys.executable, "-c", START, name], capture_output=True, text=True, timeout=90,
                       encoding="utf-8", errors="replace")
    return name, r.returncode, r.stderr


if __name__ == "__main__":
    failed = 0
    with ThreadPoolExecutor(4) as pool:
        for name, code, err in pool.map(run, groups()):
            last = [ln for ln in err.splitlines() if ln.strip()][-1:]
            print("ok  " if code == 0 else "FAIL", name, "-", *last)
            if code:
                failed += 1
                at = err.find("======")
                # Passed, then crashed: the trace is all there is to go on.
                print(f"exit code {code}\n" + (err[at:][:3000] if at >= 0 else err[-3000:]))
    sys.exit(bool(failed))
