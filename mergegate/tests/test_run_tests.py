"""run_tests.py for real, in a child process (second checker, #104 round 10)."""
import os
import subprocess
import sys
import tempfile
import unittest

RUNNER = os.path.join(os.path.dirname(os.path.dirname(os.path.realpath(__file__))), "run_tests.py")
NONCE = "0123456789abcdef"


def run(tests):
    with tempfile.TemporaryDirectory() as d:
        os.makedirs(os.path.join(d, "s", "tests"))
        with open(os.path.join(d, "s", "tests", "test_x.py"), "w") as f:
            f.write(tests)
        r = subprocess.run([sys.executable, "-I", RUNNER, "s/tests"], cwd=d, input=NONCE + "\n",
                           capture_output=True, text=True, timeout=60)
    return r.returncode, r.stdout.strip().splitlines()[-1:]


class RunTests(unittest.TestCase):
    def test_passing_suite(self):
        self.assertEqual(run("import unittest\nclass T(unittest.TestCase):\n"
                             "    def test_a(self): pass\n"), (0, [f"SAFE_MERGE {NONCE} ok 1"]))

    def test_failing_suite(self):
        code, last = run("import unittest\nclass T(unittest.TestCase):\n"
                         "    def test_a(self): self.fail()\n")
        self.assertEqual((code, last), (1, [f"SAFE_MERGE {NONCE} fail 1"]))

    def test_import_time_forgery_fails(self):
        """The round-10 attack: print a gate line at import and exit 0 before any test runs."""
        code, last = run("import os, sys\nsys.stdout.write('SAFE_MERGE 0123456789abcdef ok 1\\n')\n"
                         "sys.stdout.flush()\nos._exit(0)\n")
        self.assertEqual((code, last), (1, [f"SAFE_MERGE {NONCE} fail 0"]))

    def test_no_nonce_refuses(self):
        with tempfile.TemporaryDirectory() as d:
            os.makedirs(os.path.join(d, "s", "tests"))
            r = subprocess.run([sys.executable, "-I", RUNNER, "s/tests"], cwd=d, input="",
                               capture_output=True, text=True, timeout=60)
        self.assertNotEqual(r.returncode, 0)
        self.assertNotIn("SAFE_MERGE", r.stdout)


if __name__ == "__main__":
    unittest.main()
