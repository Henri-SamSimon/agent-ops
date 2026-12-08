#!/usr/bin/env python3
"""The gate's own test runner (second checker, #104 rounds 8 and 10): safe_merge.py runs every
suite with `python -I mergegate/run_tests.py <start dir>` from the main checkout and never parses
the PR's own output.

  parent        reads this run's nonce from stdin (not argv or env: a test could read those of
                its parent process), starts the suite in a child process and alone writes the
                last line `SAFE_MERGE <nonce> ok|fail <tests run>` on stdout
  child         `-I` (no PYTHONPATH, user site or sitecustomize from the PR's folder), unittest
                discover (import errors and SystemExit count as errors); it reports
                "<tests run> ok|fail" through a pipe and nothing else. No report (a test called
                os._exit, the process died) = FAILED

ACCEPTED LIMIT (not fixed, and not fixable here): test code runs in the child, so code written
to lie can still write a false "<n> ok" into the report pipe (its fd number is on the child's
argv) and exit 0. No runner can stop code from lying about its own result while it runs inside
the thing that reports. What this design does stop: printing the gate's line, learning the
nonce, and an accidental early exit counting as a pass. The defence against deliberately lying
tests is the review: the second checker (MEDIUM/HIGH/security) and the Claude review read the
test code; LOW merges skip the second checker, so LOW is only for changes a reader can check.
Usage: echo <nonce> | python3 -I run_tests.py <start dir>
"""

import os
import re
import subprocess
import sys
import unittest


def child(start, fd):
    sys.path.insert(0, os.getcwd())      # like `python -m unittest` from the repo root
    ok, ran = False, 0
    try:
        suite = unittest.defaultTestLoader.discover(start)
        result = unittest.TextTestRunner(stream=sys.stderr, verbosity=1).run(suite)
        ran = result.testsRun
        ok = result.wasSuccessful() and ran > 0
    except BaseException:                # anything escaping discovery or the run = failed
        ok = False
    os.write(fd, f"{ran} {'ok' if ok else 'fail'}\n".encode())
    os._exit(0 if ok else 1)


def parent(start):
    nonce = sys.stdin.readline().strip()
    if not re.fullmatch(r"[0-9a-f]{16,}", nonce):
        sys.exit("run_tests.py: no nonce on stdin")
    r, w = os.pipe()
    try:
        p = subprocess.run([sys.executable, "-I", os.path.realpath(__file__), "--child", start,
                            str(w)], pass_fds=(w,), stdin=subprocess.DEVNULL, stdout=sys.stderr)
        code = p.returncode
    except OSError:
        code = -1
    os.close(w)
    with os.fdopen(r) as f:
        report = f.read(64)
    m = re.fullmatch(r"([0-9]+) (ok|fail)\n", report)
    ran = int(m.group(1)) if m else 0
    ok = code == 0 and m is not None and m.group(2) == "ok" and ran > 0
    sys.stdout.write(f"SAFE_MERGE {nonce} {'ok' if ok else 'fail'} {ran}\n")
    sys.stdout.flush()
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    if len(sys.argv) == 4 and sys.argv[1] == "--child":
        child(sys.argv[2], int(sys.argv[3]))
    elif len(sys.argv) == 2:
        parent(sys.argv[1])
    else:
        sys.exit(__doc__)
