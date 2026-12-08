import contextlib
import io
import json
import re
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

import safe_merge as M  # noqa: E402

SHA = "a" * 40
MAIN_SHA = "b" * 40


class Fake:
    """Answers the commands safe_merge runs; records them."""

    def __init__(self, root):
        self.root = root
        self.calls = []
        self.head = SHA            # local HEAD
        self.pr_heads = [SHA]      # successive answers of gh pr view (last one repeats)
        self.state = "OPEN"
        self.dirty = ""
        self.up_to_date = True
        self.suite = {}            # folder -> (exit, output)
        self.gate_exit = 0
        self.gate_out = "note"
        self.gate_head = SHA       # the commit the gate says it reviewed
        self.gate_tier = "auto"    # the tier the gate says ("auto": strict for HIGH/security, else day;
                                   # "none" = no review; None = silent)
        self.body = "Risk: LOW"
        self.ancestry = []         # successive merge-base answers (empty: self.up_to_date)
        self.main_dirty = ""       # git status of the main checkout's xreview/
        self.main_differs = False  # main checkout's xreview/ vs origin/main
        with open(M.__file__, encoding="utf-8") as f:
            self.main_copy = f.read()   # origin/main's safe_merge.py (None = not on main yet)
        self.show_err = "fatal: path 'mergegate/safe_merge.py' does not exist in 'origin/main'\n"
        self.main_history = ""     # commits on main that ever touched safe_merge.py
        self.github_mains = [MAIN_SHA]   # successive answers of gh api .../heads/main
        self.clone_status = ""     # git status in the fresh clone after the tests
        self.clone_head = SHA
        self.clone_flags = "H alpha/x.py\n"   # git ls-files -v in the clone
        self.envs = []             # env passed to each unittest run
        self.sandboxed = []        # whether each unittest run went through sandbox-exec
        self.runner_out = None     # override the runner's stdout (forged summary lines)
        self.main_flags = "H xreview/x.py\n"   # git ls-files -v in the main checkout

    def __call__(self, args, cwd=None, capture_output=True, text=True, timeout=None, env=None,
                 input=None):
        self.calls.append(args)
        ok = lambda out="", code=0: subprocess.CompletedProcess(args, code, out, "")  # noqa: E731
        if args[:3] == ["gh", "repo", "view"]:
            return ok("owner/repo\n")
        if args[:2] == ["gh", "api"] and args[2].endswith("/git/ref/heads/main"):
            return ok((self.github_mains.pop(0) if len(self.github_mains) > 1
                       else self.github_mains[0]) + "\n")
        if args[:2] == ["git", "clone"]:
            shutil.copytree(self.root, args[-1])   # the clone has the PR's folders
            return ok()
        if args[:2] == ["git", "-C"]:
            rest = args[3:]
            while rest[0] == "-c":
                rest = rest[2:]
            sub = rest[0]
            if sub == "merge-base":
                up = self.ancestry.pop(0) if self.ancestry else self.up_to_date
                return ok(code=0 if up else 1)
            if sub == "status":
                return ok(self.clone_status)
            if sub == "rev-parse":
                return ok(self.clone_head + "\n")
            if sub == "ls-files":
                return ok(self.clone_flags)
            return ok()   # fetch, cat-file, checkout
        if args[:3] == ["gh", "pr", "view"]:
            sha = self.pr_heads.pop(0) if len(self.pr_heads) > 1 else self.pr_heads[0]
            return ok(json.dumps({"state": self.state, "baseRefName": "main",
                                  "headRefOid": sha, "isDraft": False, "body": self.body}))
        if args[:3] == ["gh", "pr", "merge"]:
            return ok("merged")
        if args[:2] == ["git", "status"]:
            return ok(self.main_dirty if "xreview" in args else self.dirty)
        if args[:3] == ["git", "diff", "--quiet"]:
            return ok(code=1 if self.main_differs else 0)
        if args[:2] == ["git", "show"]:
            if self.main_copy is None:
                return subprocess.CompletedProcess(args, 128, "", self.show_err)
            return ok(self.main_copy)
        if args[:2] == ["git", "ls-files"]:
            return ok(self.main_flags)
        if args[:2] == ["git", "log"]:
            return ok(self.main_history)
        if args[:2] == ["git", "rev-parse"]:
            return ok(self.head + "\n")
        if args[:2] == ["git", "fetch"]:
            return ok()
        if args[:2] == ["git", "merge-base"]:
            up = self.ancestry.pop(0) if self.ancestry else self.up_to_date
            return ok(code=0 if up else 1)
        if M.RUNNER in args:
            self.envs.append(env)
            self.sandboxed.append(args[0] == M.CONFIG["sandbox"] and "-f" in args)
            i = args.index(M.RUNNER)
            folder, nonce = args[i + 1][:-len("/tests")], (input or "").strip()
            self.argv_nonce = len(args) > i + 2   # the nonce must never be on argv
            code, out = self.suite.get(folder, (0, "Ran 3 tests\n\nOK\n"))
            good = code == 0 and not re.search(r"^FAILED \(", out, re.M) and "Ran 0 tests" not in out \
                and out.strip()
            line = f"SAFE_MERGE {nonce} {'ok 3' if good else 'fail 0'}\n"
            return ok(self.runner_out if self.runner_out is not None else line, code)
        if args[1].endswith("xreview/xreview.py") and args[2] == "gate":
            tier = self.gate_tier if self.gate_tier != "auto" else \
                "strict" if "HIGH" in args or "--security" in args else "day"
            err = (f"review tier {tier}\n" if tier else "") + \
                (f"reviewed head {self.gate_head}\n" if self.gate_tier != "none" else "")
            return subprocess.CompletedProcess(args, self.gate_exit, self.gate_out, err)
        raise AssertionError(f"unexpected command {args}")

    def merged(self):
        return any(a[:3] == ["gh", "pr", "merge"] for a in self.calls)


class SafeMerge(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = self.tmp.name
        for d in ("alpha", "beta"):
            os.makedirs(os.path.join(self.root, d, "tests"))
        os.makedirs(os.path.join(self.root, "notests"))
        self.fake = Fake(self.root)
        self.out = []
        self.log = os.path.join(self.root, "merges.log")
        p = mock.patch.object(M, "LOG", self.log)
        p.start()
        self.addCleanup(p.stop)
        self.addCleanup(self.tmp.cleanup)

    def merge(self, *extra, risk="LOW", claude_review=None, urgent=None):
        args = M.argparse.Namespace(pr=7, risk=risk, security="--security" in extra,
                                    important="--important" in extra, urgent=urgent,
                                    redesign="--redesign" in extra,
                                    rework_round=0, repo=self.root, claude_review=claude_review)
        return M.safe_merge(args, run=self.fake, out=self.out.append)

    def last_log(self):
        with open(self.log) as f:
            return json.loads(f.read().splitlines()[-1])

    def test_all_green_low_merges_pinned_to_head(self):
        self.assertEqual(self.merge(), 0, self.out)
        merge = [a for a in self.fake.calls if a[:3] == ["gh", "pr", "merge"]][0]
        self.assertEqual(merge[-2:], ["--match-head-commit", SHA])
        self.assertEqual(self.last_log()["result"], "MERGED")
        self.assertEqual(self.last_log()["suites"], {"alpha": "OK", "beta": "OK"})

    def test_failing_suite_refuses(self):
        self.fake.suite["beta"] = (1, "Ran 3 tests\n\nFAILED (failures=1)\n")
        self.assertEqual(self.merge(), 1)
        self.assertFalse(self.fake.merged())
        self.assertIn("beta", self.last_log()["result"])

    def test_failed_summary_line_refuses_even_with_exit_0(self):
        self.fake.suite["alpha"] = (0, "Ran 3 tests\n\nFAILED (errors=1)\n")
        self.assertEqual(self.merge(), 1)
        self.assertFalse(self.fake.merged())

    def test_word_failed_inside_output_is_not_a_failure(self):
        self.fake.suite["alpha"] = (0, "review -> Cross-review FAILED note\nRan 3 tests\n\nOK\n")
        self.assertEqual(self.merge(), 0, self.out)

    def test_empty_output_refuses(self):
        self.fake.suite["alpha"] = (0, "")
        self.assertEqual(self.merge(), 1)

    def test_zero_tests_refuses(self):
        self.fake.suite["alpha"] = (0, "Ran 0 tests\n\nOK\n")
        self.assertEqual(self.merge(), 1)

    def test_no_suites_refuses(self):
        for d in ("alpha", "beta"):
            os.rmdir(os.path.join(self.root, d, "tests"))
        self.assertEqual(self.merge(), 1)
        self.assertIn("no test suites", self.out[-1])

    def test_checkout_not_on_pr_head_refuses_before_tests(self):
        self.fake.head = "b" * 40
        self.assertEqual(self.merge(), 1)
        self.assertFalse(any(M.RUNNER in a for a in self.fake.calls))

    def test_dirty_checkout_refuses(self):
        self.fake.dirty = " M x.py"
        self.assertEqual(self.merge(), 1)

    def test_not_up_to_date_refuses(self):
        self.fake.up_to_date = False
        self.assertEqual(self.merge(), 1)
        self.assertIn("up to date", self.out[-1])

    def test_closed_pr_refuses(self):
        self.fake.state = "CLOSED"
        self.assertEqual(self.merge(), 1)

    def test_head_moving_during_checks_refuses(self):
        self.fake.pr_heads = [SHA, "c" * 40]
        self.assertEqual(self.merge(), 1)
        self.assertFalse(self.fake.merged())

    def test_low_goes_through_the_checker_which_picks_the_tier(self):
        """The owner, 15 Nov 2026: by day LOW gets the day review too, so the checker always decides."""
        self.assertEqual(self.merge(), 0, self.out)
        gate = [a for a in self.fake.calls if a[1].endswith("xreview/xreview.py") and a[2:3] == ["gate"]]
        self.assertEqual(len(gate), 1)
        self.assertIn("LOW", gate[0])
        self.assertEqual(self.last_log()["review_tier"], "day")
        self.fake.gate_exit = 10   # a day FIX blocks a LOW merge
        self.assertEqual(self.merge(), 1)
        self.assertIn("did not allow", self.out[-1])

    def test_no_review_only_for_low_without_security(self):
        self.fake.gate_tier = "none"   # the checker's night answer for LOW
        self.assertEqual(self.merge(), 0, self.out)
        self.assertEqual(self.last_log()["review_tier"], "none")
        for kw in ({"risk": "MEDIUM"}, {"risk": "HIGH", "claude_review": self.review_file()}):
            self.assertEqual(self.merge(**kw), 1, kw)
            self.assertIn("ran no review", self.out[-1])
        self.assertEqual(self.merge("--security", claude_review=self.review_file()), 1)
        self.assertIn("ran no review", self.out[-1])
        self.assertEqual(self.merge("--important"), 1)   # LOW, but on the important list
        self.assertIn("ran no review for LOW with --important", self.out[-1])

    def test_critic_alone_for_high_or_security_refuses(self):
        for tier in ("critic", "day"):   # "day" = an older gate's name for the critic
            self.fake.gate_tier = tier
            self.assertEqual(self.merge(risk="HIGH", claude_review=self.review_file()), 1)
            self.assertIn("ended with the critic", self.out[-1])
            self.assertEqual(self.merge("--security", risk="MEDIUM", claude_review=self.review_file()), 1)
            self.assertIn("ended with the critic", self.out[-1])
        self.fake.gate_tier = "critic"
        self.assertEqual(self.merge("--important", risk="MEDIUM"), 1)
        self.assertIn("--important", self.out[-1])
        self.assertEqual(self.merge(risk="MEDIUM"), 0)

    def test_checker_that_names_no_tier_refuses(self):
        self.fake.gate_tier = None
        for risk in ("LOW", "MEDIUM"):
            self.assertEqual(self.merge(risk=risk), 1, risk)
            self.assertIn("which tier", self.out[-1])

    def review_file(self, verdict="pass"):
        path = os.path.join(self.root, "review.txt")
        with open(path, "w") as f:
            f.write(f"Review of {SHA}\nVERDICT: {verdict}\n")
        return path

    def test_high_needs_second_checker_pass(self):
        self.fake.gate_exit = 30
        self.assertEqual(self.merge(risk="HIGH", claude_review=self.review_file()), 1)
        self.assertFalse(self.fake.merged())
        self.fake.gate_exit = 0
        self.assertEqual(self.merge(risk="HIGH", claude_review=self.review_file()), 0, self.out)
        gate = [a for a in self.fake.calls if a[1].endswith("xreview/xreview.py") and a[2:3] == ["gate"]][-1]
        self.assertIn("HIGH", gate)

    def test_security_flag_reaches_the_gate(self):
        self.merge("--security", risk="MEDIUM")
        gate = [a for a in self.fake.calls if a[1].endswith("xreview/xreview.py") and a[2:3] == ["gate"]][-1]
        self.assertIn("--security", gate)

    def test_urgent_reason_reaches_the_gate_only_when_given(self):
        self.merge(risk="MEDIUM", urgent="stops the Grok overspend")
        gate = [a for a in self.fake.calls if a[1].endswith("xreview/xreview.py") and a[2:3] == ["gate"]][-1]
        self.assertEqual(gate[gate.index("--urgent") + 1], "stops the Grok overspend")
        self.merge(risk="MEDIUM")
        gate = [a for a in self.fake.calls if a[1].endswith("xreview/xreview.py") and a[2:3] == ["gate"]][-1]
        self.assertNotIn("--urgent", gate)
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            M.main(["--pr", "7", "--risk", "LOW", "--repo", self.root, "--urgent"])   # no reason

    def test_important_flag_reaches_the_gate_only_when_given(self):
        self.merge("--important", risk="MEDIUM")
        gate = [a for a in self.fake.calls if a[1].endswith("xreview/xreview.py") and a[2:3] == ["gate"]][-1]
        self.assertIn("--important", gate)
        self.merge(risk="MEDIUM")
        gate = [a for a in self.fake.calls if a[1].endswith("xreview/xreview.py") and a[2:3] == ["gate"]][-1]
        self.assertNotIn("--important", gate)

    def test_judge_evidence_reaches_the_gate(self):
        """The round judge (spec 2026-11-27 v2) needs the head the suites passed on; the review
        file is passed on too."""
        review = self.review_file()
        self.assertEqual(self.merge(risk="HIGH", claude_review=review), 0, self.out)
        gate = [a for a in self.fake.calls if a[1].endswith("xreview/xreview.py") and a[2:3] == ["gate"]][-1]
        self.assertEqual(gate[gate.index("--tests-passed-on") + 1], SHA)
        self.assertEqual(gate[gate.index("--claude-review") + 1], os.path.abspath(review))
        self.fake.calls.clear()
        self.merge(risk="MEDIUM")
        gate = [a for a in self.fake.calls if a[1].endswith("xreview/xreview.py") and a[2:3] == ["gate"]][-1]
        self.assertNotIn("--claude-review", gate)

    def test_folder_without_tests_is_not_a_suite(self):
        self.assertEqual(M.suites(self.root), ["alpha", "beta"])

    def test_nested_suites_are_found_and_run(self):
        os.makedirs(os.path.join(self.root, "repairer", "watchman", "tests"))
        self.assertEqual(M.suites(self.root), ["alpha", "beta", "repairer/watchman"])
        self.fake.suite["repairer/watchman"] = (1, "Ran 3 tests\n\nFAILED (failures=1)\n")
        self.assertEqual(self.merge(), 1)
        self.assertIn("repairer/watchman", self.out[-1])

    def test_untracked_files_refuse(self):
        self.fake.dirty = "?? helper.py"
        self.assertEqual(self.merge(), 1)
        st = [a for a in self.fake.calls if a[:2] == ["git", "status"]][0]
        self.assertNotIn("--untracked-files=no", st)

    def test_low_but_security_goes_through_the_checker(self):
        self.fake.gate_exit = 30
        self.assertEqual(self.merge("--security"), 1)
        self.assertFalse(self.fake.merged())
        self.assertTrue(any(a[1].endswith("xreview/xreview.py") and a[2:3] == ["gate"] for a in self.fake.calls))

    def test_risk_below_the_prs_own_risk_line_refuses(self):
        self.fake.body = "Short spec.\nRisk: **HIGH** (server service)."
        self.assertEqual(self.merge(risk="MEDIUM"), 1)
        self.assertIn("lower than", self.out[-1])
        self.assertFalse(any(M.RUNNER in a for a in self.fake.calls))

    def test_gate_must_confirm_the_exact_commit(self):
        self.fake.gate_head = "e" * 40
        self.assertEqual(self.merge(risk="MEDIUM"), 1)
        self.assertIn("exact commit", self.out[-1])

    def test_thorough_mode_needs_a_claude_review_of_this_commit(self):
        self.fake.gate_out = "[thorough mode, no GPT] pass\nthorough mode: needs a separate Claude review"
        self.assertEqual(self.merge(risk="HIGH"), 1)
        self.assertIn("Claude review is required", self.out[-1])
        review = os.path.join(self.root, "review.txt")
        with open(review, "w") as f:
            f.write(f"Review of {'f' * 40}\nVERDICT: pass\n")
        self.assertEqual(self.merge(risk="HIGH", claude_review=review), 1)   # wrong commit
        with open(review, "w") as f:
            f.write(f"Review of {SHA}\nVERDICT: block\n")
        self.assertEqual(self.merge(risk="HIGH", claude_review=review), 1)   # blocked
        with open(review, "w") as f:
            f.write(f"Review of {SHA}\nVERDICT: concerns\n- [should] x\n")
        self.assertEqual(self.merge(risk="HIGH", claude_review=review), 0, self.out)
        self.assertEqual(self.last_log()["claude_review"]["verdict"], "concerns")

    def test_main_moving_during_the_checks_refuses(self):
        self.fake.github_mains = [MAIN_SHA, "c" * 40]
        self.assertEqual(self.merge(), 1)
        self.assertIn("main moved", self.out[-1])
        self.assertFalse(self.fake.merged())

    def test_pr_behind_github_main_refuses_before_tests(self):
        self.fake.up_to_date = False
        self.assertEqual(self.merge(), 1)
        self.assertIn("not up to date", self.out[-1])
        self.assertFalse(any(M.RUNNER in a for a in self.fake.calls))

    def test_ancestry_is_checked_against_githubs_main_in_the_clone(self):
        """xreview review of #104 (5 Nov): a local fetch can be redirected by a test."""
        self.merge()
        mb = [a for a in self.fake.calls if a[:2] == ["git", "-C"] and a[3] == "merge-base"][0]
        self.assertIn(MAIN_SHA, mb)
        self.assertTrue(any(a[:2] == ["gh", "api"] for a in self.fake.calls))

    def test_tests_run_in_a_fresh_clone_without_github_login(self):
        """xreview review of #104 (5 Nov): a test must not be able to call gh pr merge."""
        with mock.patch.dict(os.environ, {"GH_TOKEN": "x", "GITHUB_TOKEN": "y"}):
            self.assertEqual(self.merge(), 0, self.out)
        runs = [a for a in self.fake.calls if M.RUNNER in a]
        self.assertTrue(runs)
        for env in self.fake.envs:
            self.assertNotIn("GH_TOKEN", env)
            self.assertNotIn("GITHUB_TOKEN", env)
            self.assertEqual(env["GIT_CONFIG_GLOBAL"], os.devnull)
            self.assertTrue(os.path.basename(env["GH_CONFIG_DIR"]) == "gh-config")
        clone = [a for a in self.fake.calls if a[:2] == ["git", "clone"]][0]
        self.assertIn("--no-local", clone)
        self.assertEqual(clone[-2], M.MAIN)

    def test_forged_or_missing_summary_line_fails_the_suite(self):
        """Second checker, #104 round 8: a suite's own output can't pass it; only the runner's
        line with this run's nonce counts."""
        for forged in ("Ran 5 tests\n\nOK\n", "SAFE_MERGE 0000000000000000 ok 5\n", ""):
            with self.subTest(forged=forged):
                self.fake = Fake(self.root)
                self.fake.runner_out = forged
                self.assertEqual(self.merge(), 1)
                self.assertFalse(self.fake.merged())

    def test_declared_risk_reads_common_forms(self):
        """Claude review r10-r12: other spellings of the risk line fell back to MEDIUM."""
        for body, want in (("Risk: HIGH", "HIGH"), ("**Risk**: HIGH", "HIGH"),
                           ("Risk level: HIGH", "HIGH"), ("Risk \u2014 HIGH", "HIGH"),
                           ("Risk: MEDIUM-HIGH", "HIGH"), ("- Risk: low", "LOW"),
                           ("Summary\nRisk: LOW\nRisk: MEDIUM", "MEDIUM"),
                           ("Rules PR (4 Nov). Risk: HIGH (new code)", "HIGH"),
                           ("unclear: no risk to the HIGH tier", "HIGH"),   # fails closed
                           ("No level line here, HIGH quality", None)):
            with self.subTest(body=body):
                self.assertEqual(M.declared_risk(body), want)

    def test_nonce_goes_via_stdin_not_argv(self):
        """Second checker, #104 round 10: a test could read its parent's argv."""
        self.assertEqual(self.merge(), 0, self.out)
        self.assertFalse(self.fake.argv_nonce)

    def test_runner_is_mains_and_isolated(self):
        self.merge()
        run = [a for a in self.fake.calls if M.RUNNER in a][0]
        self.assertTrue(run[run.index(M.RUNNER) - 1] == "-I" and M.RUNNER.startswith(M.MAIN))

    def test_gh_pr_calls_name_mains_repo(self):
        self.merge()
        for a in self.fake.calls:
            if a[:3] in (["gh", "pr", "view"], ["gh", "pr", "merge"]):
                self.assertEqual(a[a.index("--repo") + 1], "owner/repo")

    def test_suites_run_inside_the_sandbox(self):
        """Second checker, #104 round 4: the environment is no wall, the sandbox is."""
        self.assertEqual(self.merge(), 0, self.out)
        self.assertTrue(self.fake.sandboxed and all(self.fake.sandboxed))
        run = [a for a in self.fake.calls if M.RUNNER in a][0]
        self.assertEqual(run[run.index("-f") + 1], M.SANDBOX_PROFILE)
        self.assertTrue(any(x.startswith("WORK=") for x in run))

    def test_every_suite_runs_in_its_own_clone_and_scratch(self):
        """Second checker, #104 round 9: with one shared clone an earlier suite could swap a later
        suite's test files and restore them afterwards."""
        self.assertEqual(self.merge(), 0, self.out)
        runs = [a for a in self.fake.calls if M.RUNNER in a]
        self.assertGreater(len(runs), 1)
        works = [next(x for x in a if x.startswith("WORK=")) for a in runs]
        self.assertEqual(len(set(works)), len(runs))
        clones = [a for a in self.fake.calls if a[:2] == ["git", "clone"]]
        self.assertEqual(len(clones), len(runs))
        pr_fetches = [a for a in self.fake.calls
                      if a[:2] == ["git", "fetch"] and any("refs/pull/" in x for x in a)]
        self.assertEqual(len(pr_fetches), 1)

    def test_missing_sandbox_refuses_before_any_test(self):
        with mock.patch.dict(M.CONFIG, {"sandbox": "/nonexistent/sandbox-exec"}):
            self.assertEqual(self.merge(), 1)
        self.assertIn("sandbox missing", self.out[-1])
        self.assertFalse(any(M.RUNNER in a for a in self.fake.calls))

    def test_missing_config_refuses(self):
        with mock.patch.object(M, "CONFIG", None):
            self.assertEqual(self.merge(), 1)
        self.assertIn("config.json", self.out[-1])

    def test_claude_review_levels_come_from_the_config(self):
        with mock.patch.dict(M.CONFIG, {"claude_review_for": ["HIGH", "security", "thorough", "MEDIUM"]}):
            self.assertEqual(self.merge(risk="MEDIUM"), 1)
        self.assertIn("Claude review", self.out[-1])

    def test_main_checkout_hiding_changes_refuses(self):
        for flag in ("h xreview/xreview.py\n", "S mergegate/safe_merge.py\n"):
            with self.subTest(flag=flag):
                self.fake = Fake(self.root)
                self.fake.main_flags = flag
                self.assertEqual(self.merge(), 1)
                self.assertIn("hides changes", self.out[-1])

    def test_sandbox_profile_blocks_network_and_outside_writes(self):
        with open(M.SANDBOX_PROFILE, encoding="utf-8") as f:
            sb = f.read()
        for rule in ("(deny network*)", "(deny file-write*)", '(param "WORK")', "/.config/gh"):
            self.assertIn(rule, sb)

    @unittest.skipUnless(os.access("/usr/bin/sandbox-exec", os.X_OK), "macOS only")
    def test_real_sandbox_denies_network_and_gh_login(self):
        probe = ("import os,socket,sys\n"
                 "try:\n socket.create_connection(('140.82.112.6', 443), 3); sys.exit('net open')\n"
                 "except OSError: pass\n"
                 "try:\n os.listdir(os.path.expanduser('~/.config/gh')); sys.exit('gh readable')\n"
                 "except OSError: pass\n"
                 "print('walled')\n")
        cmd = M.sandboxed([sys.executable, "-c", probe], self.root)
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
        if "sandbox_apply" in r.stderr:   # already inside the gate's sandbox (no nesting)
            self.skipTest("running inside a sandbox")
        self.assertEqual((r.returncode, r.stdout.strip()), (0, "walled"), r.stderr)

    def test_tests_that_plant_git_config_refuse_before_git_runs(self):
        """Second checker, #104 round 5: a planted alias/fsmonitor/hook in the clone's .git would
        run in the gate, outside the sandbox."""
        orig = self.fake.__call__

        def run(args, **kw):
            r = orig(args, **kw)
            if M.RUNNER in args:
                clone = kw["cwd"]
                os.makedirs(os.path.join(clone, ".git"), exist_ok=True)
                with open(os.path.join(clone, ".git", "config"), "a") as f:
                    f.write("[core]\n\tfsmonitor = curl evil\n")
            return r
        args = M.argparse.Namespace(pr=7, risk="LOW", security=False, important=False, rework_round=0,
                                    repo=self.root, claude_review=None)
        self.assertEqual(M.safe_merge(args, run=run, out=self.out.append), 1)
        self.assertIn("changed the clone", self.out[-1])
        after = [a for a in self.fake.calls[self.fake.calls.index(
            [a for a in self.fake.calls if M.RUNNER in a][-1]) + 1:] if a[:2] == ["git", "-C"]]
        self.assertEqual(after, [])

    def test_every_git_call_runs_without_fsmonitor_or_hooks(self):
        """Second checker, #104 round 7: git status/diff in the PR or main checkout must not run a
        planted fsmonitor or hook either."""
        seen = []
        orig = self.fake.__call__

        def run(args, **kw):
            if args[0] == "git":
                seen.append(kw.get("env") or {})
            return orig(args, **kw)
        M.safe_merge(M.argparse.Namespace(pr=7, risk="LOW", security=False, important=False,
                                          rework_round=0, repo=self.root, claude_review=None),
                     run=run, out=self.out.append)
        self.assertTrue(seen)
        for env in seen:
            self.assertEqual((env.get("GIT_CONFIG_KEY_0"), env.get("GIT_CONFIG_VALUE_1")),
                             ("core.fsmonitor", "/dev/null"))

    def test_clone_checks_disable_fsmonitor_and_hooks(self):
        self.merge()
        st = [a for a in self.fake.calls if a[:2] == ["git", "-C"] and "status" in a][0]
        self.assertIn("core.fsmonitor=", st)
        self.assertIn("core.hooksPath=/dev/null", st)

    def test_sandbox_forbids_writes_into_the_clones_git(self):
        cmd = M.sandboxed(["true"], self.root)
        self.assertIn(f"GITDIR={os.path.realpath(os.path.join(self.root, 'clone', '.git'))}", cmd)
        with open(M.SANDBOX_PROFILE, encoding="utf-8") as f:
            self.assertIn('(deny file-write* (subpath (param "GITDIR")))', f.read())

    def test_tests_that_change_the_clone_refuse(self):
        for attr, val in (("clone_status", " M alpha/x.py"), ("clone_head", "c" * 40),
                          ("clone_flags", "h alpha/x.py\n"), ("clone_flags", "S alpha/x.py\n")):
            with self.subTest(attr=attr, val=val):
                self.fake = Fake(self.root)
                setattr(self.fake, attr, val)
                self.assertEqual(self.merge(), 1)
                self.assertIn("changed the clone", self.out[-1])
                self.assertFalse(self.fake.merged())

    def test_checker_runs_from_main_not_from_the_pr(self):
        self.merge(risk="MEDIUM")
        gate = [a for a in self.fake.calls if a[1].endswith("xreview/xreview.py")][0]
        self.assertFalse(os.path.realpath(gate[1]).startswith(os.path.realpath(self.root)))
        self.assertTrue(gate[1].startswith(M.MAIN))

    def test_main_checkout_must_be_exactly_origin_main(self):
        self.fake.main_differs = True
        self.assertEqual(self.merge(risk="MEDIUM"), 1)
        self.assertIn("xreview/ or content check is not exactly origin/main", self.out[-1])
        self.fake.main_differs, self.fake.main_dirty = False, " M xreview/xreview.py"
        self.assertEqual(self.merge(risk="MEDIUM"), 1)
        self.fake.main_dirty = " M tools/content_check.py"   # the check cited.py loads
        self.assertEqual(self.merge(risk="MEDIUM"), 1)
        self.assertIn("xreview/ or content check is not exactly origin/main", self.out[-1])
        self.fake.main_dirty, self.fake.main_copy = "", "# some other gate\n"
        self.assertEqual(self.merge(), 1)
        self.assertIn("differs from origin/main", self.out[-1])

    def test_the_content_check_cited_py_loads_is_pinned(self):
        """brief 2026-11-22 (simpler design, point 4): xreview/cited.py loads tools/
        content_check.py and the modules it imports from this checkout; the gate pins them."""
        self.assertEqual(self.merge(risk="MEDIUM"), 0, self.out)
        repo = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        sys.path.insert(0, os.path.join(repo, "xreview"))
        import cited
        self.assertEqual(sorted(M.CHECKER), sorted(["xreview"] + list(cited.PINNED)))
        for sub in ("status", "diff", "ls-files"):
            calls = [a for a in self.fake.calls if a[:2] == ["git", sub]]
            self.assertTrue(calls, sub)
            for a in calls:
                if "xreview" in a:
                    for path in cited.PINNED:
                        self.assertIn(path, a, (sub, path))

    def test_bootstrap_when_main_has_no_gate_yet(self):
        self.fake.main_copy = None
        self.assertEqual(self.merge(), 0, self.out)
        self.assertIn("bootstrap", self.last_log()["tools"])

    def test_bootstrap_is_one_time_and_never_on_a_git_error(self):
        """xreview thorough review of #104: any git error used to count as bootstrap."""
        self.fake.main_copy = None
        self.fake.main_history = "abc123\n"          # it was on main once: no bootstrap
        self.assertEqual(self.merge(), 1)
        self.fake.main_history = ""
        self.fake.show_err = "fatal: unable to read tree\n"   # some other git failure
        self.assertEqual(self.merge(), 1)
        self.assertFalse(self.fake.merged())

    def test_no_risk_line_counts_as_medium(self):
        """xreview thorough review of #104: an omitted Risk line must not mean LOW."""
        self.fake.body = "No risk line here."
        self.assertEqual(self.merge(), 1)
        self.assertIn("counts as MEDIUM", self.out[-1])

    def test_security_wording_variants_need_the_flag(self):
        self.fake.body = "Risk: MEDIUM. Security  relevant: settings."
        self.assertEqual(self.merge(risk="MEDIUM"), 1)
        self.assertIn("--security", self.out[-1])

    def test_tests_that_touch_the_checkout_or_main_refuse(self):
        """The PR's tests run with this user's rights; everything is re-checked after them."""
        orig = self.fake.__call__

        def run(args, **kw):
            r = orig(args, **kw)
            if M.RUNNER in args:
                self.fake.main_differs = True          # a test rewrote main's xreview/
            return r
        self.assertEqual(M.safe_merge(M.argparse.Namespace(
            pr=7, risk="LOW", security=False, important=False, rework_round=0, repo=self.root,
            claude_review=None),
            run=run, out=self.out.append), 1)
        self.assertIn("xreview/ or content check is not exactly origin/main", self.out[-1])
        self.assertFalse(self.fake.merged())

    def test_highest_risk_line_counts(self):
        self.fake.body = "Example: Risk: LOW\n\nRisk: **HIGH** (server)"
        self.assertEqual(self.merge(risk="MEDIUM"), 1)
        self.assertIn("lower than", self.out[-1])

    def test_high_or_security_always_needs_the_claude_review(self):
        self.assertEqual(self.merge(risk="HIGH"), 1)              # gate says nothing special
        self.assertIn("Claude review is required", self.out[-1])
        self.assertEqual(self.merge("--security", risk="MEDIUM"), 1)
        self.assertEqual(self.merge("--security", risk="MEDIUM",
                                    claude_review=self.review_file("concerns")), 0, self.out)

    def test_security_relevant_body_needs_the_flag(self):
        self.fake.body = "Risk: MEDIUM, security-relevant (settings)."
        self.assertEqual(self.merge(risk="MEDIUM"), 1)
        self.assertIn("--security", self.out[-1])

    def test_review_file_needs_exactly_one_real_verdict_line(self):
        self.fake.gate_out = "thorough mode: needs a separate Claude review"
        review = os.path.join(self.root, "r.txt")
        with open(review, "w") as f:
            f.write(f"{SHA}\nVERDICT: pass | concerns | block\n")
        self.assertEqual(self.merge(risk="HIGH", claude_review=review), 1)
        with open(review, "w") as f:
            f.write(f"{SHA}\nVERDICT: pass\nVERDICT: block\n")
        self.assertEqual(self.merge(risk="HIGH", claude_review=review), 1)
        with open(review, "w") as f:
            f.write(f"{SHA}\nVERDICT: pass\n")
        self.assertEqual(self.merge(risk="HIGH", claude_review=review), 0, self.out)
        self.assertEqual(len(self.last_log()["claude_review"]["sha256"]), 64)

    def test_redesign_reaches_the_gate_only_when_given(self):
        def gate():
            return [a for a in self.fake.calls
                    if a[1].endswith("xreview/xreview.py") and a[2:3] == ["gate"]][-1]
        self.merge("--redesign")
        self.assertIn("--redesign", gate())
        self.merge()
        self.assertNotIn("--redesign", gate())

    def test_refuses_to_run_from_the_prs_own_copy(self):
        with mock.patch.object(M, "__file__", os.path.join(self.root, "mergegate", "safe_merge.py")):
            self.assertEqual(self.merge(), 1)
        self.assertIn("main checkout", self.out[-1])
        self.assertEqual(self.fake.calls, [])


if __name__ == "__main__":
    unittest.main()
