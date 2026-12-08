"""Verifier for the night re-check (night_recheck.py, night_pull.py): dry-run nights against a
test queue folder with fake models and a fake clock (brief 2026-11-16-night-recheck, simpler
shape briefs/2026-11-20-night-recheck-simpler-design.md).

Run: python3 -m unittest discover -s xreview/tests -q
"""

import datetime as dt
import fcntl
import io
import json
import os
import subprocess
import sys
from contextlib import redirect_stdout
from zoneinfo import ZoneInfo

from test_xreview import Base, RULES, X, XR, answer, sample

sys.path.insert(0, XR)
import night_recheck as N  # noqa: E402
import night_pull as P  # noqa: E402

VIE = ZoneInfo("Europe/Vienna")

# the night under test ended yesterday morning (Vienna), so the fake clock is in the past and
# the pool reading (checked against the real clock inside review) stays fresh
B = dt.datetime.now(VIE).date() - dt.timedelta(days=1)
D = B.isoformat()


def at(day, hh, mm):
    """day 0 = the morning B, -1 = the evening before."""
    d = B + dt.timedelta(days=day)
    return dt.datetime(d.year, d.month, d.day, hh, mm, tzinfo=VIE).timestamp()


class Night(Base):
    def setUp(self):
        super().setUp()
        self.queue = self.cfg["critic"]["night_queue"]
        os.makedirs(self.queue)
        self.log = os.path.join(self.tmp, "night", "night-recheck.jsonl")
        self.cfg["night_recheck"]["log"] = self.log
        self.save_cfg()
        self.write_pool(10, read_at=dt.datetime.fromtimestamp(at(-1, 20, 0), dt.timezone.utc))
        self.clock = at(-1, 23, 10)
        self.prompts = []

    def cfgl(self):
        return X.load_config(self.cfg_path)

    def put(self, name, sample_name, mtime, pr, uncertain=(), **kw):
        spec, diff = sample(sample_name)
        e = {"label": f"br-{name}", "pr": pr, "head_sha": "ab" * 20, "at": "2026-11-16T10:00:00Z",
             "night_tier": "strict", "brief": spec, "output": diff, "tests": "all tests passed",
             "built_by": None, "uncertain": list(uncertain), **kw}
        p = os.path.join(self.queue, f"br-{name}-abababababab.json")
        with open(p, "w") as f:
            json.dump(e, f)
        os.utime(p, (mtime, mtime))
        return os.path.basename(p)

    def models(self, fail=None):
        """Fake Grok: PASS, FIX for the planted bug (backup/prune.py); each call takes 10 min."""
        def call(model, prompt, cfg, keys):
            self.prompts.append((model, prompt))
            self.clock += 600
            if fail:
                fail(prompt)
            v = "FIX" if "backup/prune.py" in prompt else "PASS"
            return {"text": answer(v, text="deletes the wrong folders"), "tokens_in": 100,
                    "tokens_out": 10, "tokens_estimated": False, "cost_usd": 0.5}
        return {"cursor": call, "claude": call}

    def sleep(self, s):
        self.clock += s

    def go(self, t=None, calls=None, sleep=None):
        if t is not None:
            self.clock = t
        return N.run(self.cfgl(), RULES, now=lambda: self.clock, calls=calls or self.models(),
                     sleep=sleep or self.sleep)

    def rows(self, kind=None):
        return [r for r in N.load_log(self.log) if kind is None or r["kind"] == kind]

    # ---------------------------------------------------------------- the dry-run night

    def test_dry_run_night_order_pass_fix_and_nothing_moves(self):
        bug = self.put("bug", "planted-bug", 2000, pr=12)          # newer
        clean = self.put("clean", "clean", 1000, pr=11,            # older: first
                         uncertain=[{"severity": "uncertain", "kind": "tests", "where": "x.py",
                                     "text": "is the edge case tested?"}])
        self.assertEqual(self.go(), "queue empty")
        self.assertIn("Check them first", self.prompts[0][1])
        self.assertIn("is the edge case tested?", self.prompts[0][1])
        self.assertEqual(sum("### PASS A" in p for _, p in self.prompts), 2)   # strict: A + B each
        self.assertEqual(sum("### PASS B" in p for _, p in self.prompts), 2)
        self.assertEqual([r["kind"] for r in self.rows()], ["night", "start", "result", "start", "result", "end"])
        self.assertEqual([(r["file"], r["verdict"]) for r in self.rows("result")], [(clean, "PASS"), (bug, "FIX")])
        self.assertEqual(sorted(os.listdir(self.queue)), sorted([bug, clean]))   # never moved
        self.assertEqual([ln["label"] for ln in self.log_lines()],
                         ["night-br-clean-abababababab", "night-br-bug-abababababab"])
        text = P.render(D, self.rows())
        self.assertIn("In short: 2 re-checked (1 PASS, 1 FIX, 0 STOP), 0 failed", text)
        self.assertIn("ended: queue empty", text)
        self.assertIn("### FIX: PR #12 · head abababababab · br-bug", text)
        self.assertIn("deletes the wrong folders", text)

    def test_a_critic_entry_gets_the_strict_critic_not_grok(self):
        # The owner, 25 Nov 2026: a MEDIUM day merge off the important list is re-checked by the
        # strict critic (Opus), one Claude pass; Grok stays for the important list
        self.put("c", "clean", 1000, pr=5, night_tier=X.CRITIC, risk="MEDIUM",
                 uncertain=[{"severity": "uncertain", "kind": "bug", "where": "x.py",
                             "text": "racy?"}])
        self.assertEqual(self.go(), "queue empty")
        prompts = [(m, p) for m, p in self.prompts if p != "Reply OK"]
        self.assertEqual([m for m, _ in prompts], [self.cfg["critic"]["model_strict"]])
        self.assertIn("### PASS CRITIC", prompts[0][1])
        self.assertIn("racy?", prompts[0][1])
        (r,) = self.rows("result")
        self.assertEqual(r["verdict"], "PASS")
        self.assertEqual(self.log_lines()[-1]["tier"], X.CRITIC)

    def test_a_full_cursor_pool_holds_back_grok_entries_only(self):
        self.write_pool(99, read_at=dt.datetime.fromtimestamp(at(-1, 20, 0), dt.timezone.utc))
        g = self.put("g", "clean", 1000, pr=6)   # an old entry, oldest: night_tier strict (Grok)
        c = self.put("c", "clean", 2000, pr=5, night_tier=X.CRITIC, risk="MEDIUM")
        self.assertTrue(self.go().startswith("pool rule"))
        self.assertEqual([(r["file"], r["verdict"]) for r in self.rows("result")], [(c, "PASS")])
        self.assertEqual(self.rows("skip"), [])   # the Grok entry stays queued for a later night
        self.write_pool(10, read_at=dt.datetime.fromtimestamp(at(0, 20, 0), dt.timezone.utc))
        self.assertEqual(self.go(at(0, 23, 10)), "queue empty")
        self.assertEqual([r["file"] for r in self.rows("result")], [c, g])

    def test_done_is_kept_across_nights_and_a_changed_file_is_checked_again(self):
        a = self.put("a", "clean", 1000, pr=1)
        self.go()
        n = len(self.prompts)
        self.assertEqual(self.go(at(0, 23, 10)), "queue empty")
        self.assertEqual(len(self.prompts), n)                     # not paid twice
        self.put("a", "planted-bug", 3000, pr=1)                   # same name, new content
        self.go(at(1, 23, 10))
        self.assertEqual([(r["file"], r["verdict"]) for r in self.rows("result")], [(a, "PASS"), (a, "FIX")])

    # ---------------------------------------------------------------- attempts

    def test_killed_review_counts_and_a_version_gets_two_attempts(self):
        a = self.put("a", "clean", 1000, pr=1)

        def killed(prompt):
            raise SystemExit("systemd timeout")
        for night in (-1, 0):
            with self.assertRaises(SystemExit):
                self.go(at(night, 23, 10), calls=self.models(fail=killed))
        self.assertEqual(len(self.rows("start")), 2)
        self.assertEqual(self.rows("result"), [])
        n = len(self.prompts)
        self.assertEqual(self.go(at(1, 23, 10)), "queue empty")
        self.assertEqual(len(self.prompts), n)
        self.assertEqual([(r["file"], r["attempts"]) for r in self.rows("given_up")], [(a, 2)])
        self.go(at(2, 23, 10))
        self.assertEqual(len(self.rows("given_up")), 1)            # one line, once
        text = P.render(D, [r for r in self.rows() if r["night"] == D])
        self.assertIn("interrupted (attempt 1, counts as failed)", text)
        self.assertIn("1 failed", text)

    def test_failed_file_is_skipped_tonight_and_retried_next_night(self):
        a = self.put("a", "clean", 1000, pr=1)
        b = self.put("b", "planted-bug", 2000, pr=2)

        def flaky(prompt):
            if "backup/prune.py" not in prompt:
                raise X.ProviderError("timeout")
        self.assertEqual(self.go(calls=self.models(fail=flaky)), "queue empty")
        self.assertEqual([(r["file"], r["verdict"]) for r in self.rows("result")], [(a, "FAILED"), (b, "FIX")])
        self.go(at(0, 23, 10))
        self.assertEqual([(r["file"], r["verdict"], r["night"]) for r in self.rows("result")][-1],
                         (a, "PASS", (B + dt.timedelta(days=1)).isoformat()))
        self.assertEqual([r["attempt"] for r in self.rows("start") if r["file"] == a], [1, 2])

    # ---------------------------------------------------------------- brakes

    def test_cap(self):
        self.cfg["night_recheck"]["max_reviews"] = 1
        self.save_cfg()
        self.put("a", "clean", 1000, pr=1)
        b = self.put("b", "clean", 2000, pr=2)
        self.assertEqual(self.go(), "cap: 1 reviews this night")
        self.assertNotIn(b, [r["file"] for r in self.rows("start")])
        self.assertEqual(self.rows("end")[0]["why"], "cap: 1 reviews this night")

    def test_window_end(self):
        self.put("a", "clean", 1000, pr=1)
        self.assertTrue(self.go(at(0, 7, 5)).startswith("window end: less than 30 min"))
        self.assertEqual(self.prompts, [])

    def test_window_end_reached_during_the_night(self):
        for i in range(4):
            self.put(f"f{i}", "clean", 1000 + i, pr=i)
        self.assertTrue(self.go(at(0, 6, 15)).startswith("window end"))   # 10 min per review
        self.assertEqual(len(self.rows("result")), 3)              # 06:15, 06:35, 06:55 started

    def test_a_review_that_ends_after_to_starts_nothing_more(self):
        self.put("a", "clean", 1000, pr=1)
        self.put("b", "clean", 2000, pr=2)

        def slow(prompt):
            self.clock += 1200                                     # 30 min per call
        self.assertTrue(self.go(at(0, 6, 59), calls=self.models(fail=slow)).startswith("window end"))
        self.assertEqual(len(self.rows("start")), 1)

    def test_the_gap_reaching_the_deadline_says_window_end(self):
        self.put("a", "clean", 1000, pr=1)
        self.put("b", "clean", 2000, pr=2)                         # review a: 06:40-07:00
        self.assertEqual(self.go(at(0, 6, 40)), "window end: less than 30 min before 07:30")
        self.assertEqual(len(self.rows("start")), 1)

    def test_outside_window_and_off(self):
        self.put("a", "clean", 1000, pr=1)
        self.assertEqual(self.go(at(0, 12, 0)), "outside window")
        self.assertFalse(os.path.exists(self.log))
        self.cfg["night_recheck"]["enabled"] = False
        self.save_cfg()
        self.assertEqual(self.go(), "off")
        self.assertEqual(self.prompts, [])

    def test_pool_rule_with_headroom(self):
        self.put("a", "clean", 1000, pr=1)
        self.write_pool(86, read_at=dt.datetime.fromtimestamp(at(-1, 20, 0), dt.timezone.utc))
        self.assertTrue(self.go().startswith("pool rule: cursor pool at 86"))
        self.assertEqual(self.prompts, [])

    def test_pool_rule_no_reading(self):
        self.put("a", "clean", 1000, pr=1)
        os.remove(self.cfg["pool_reading"]["state_file"])
        self.assertIn("no fresh reading", self.go())

    def test_same_error_three_times_stops(self):
        for i, n in enumerate("abcd"):
            self.put(n, "clean", 1000 + i, pr=i)

        def broken(prompt):
            raise X.ProviderError("timeout")
        line = self.go(calls=self.models(fail=broken))
        self.assertTrue(line.startswith("same error 3 times in a row"), line)
        self.assertEqual(len(self.rows("result")), 3)

    def test_a_stop_no_model_gave_is_failed(self):
        self.put("a", "clean", 1000, pr=1)
        real = X.review
        X.review = lambda job, *a, **k: {"verdict": "STOP", "reason": "round limit", "models": [],
                                         "findings": [], "cost_usd": 0.0, "label": job["label"]}
        try:
            self.go()
        finally:
            X.review = real
        self.assertEqual(self.rows("result")[0]["verdict"], "FAILED")
        self.assertEqual(self.rows("result")[0]["reason"], "round limit, no model ran")

    def test_a_broken_review_log_keeps_the_verdict(self):
        self.put("bug", "planted-bug", 1000, pr=9)
        real = X.log_result
        X.log_result = lambda *a, **k: (_ for _ in ()).throw(RuntimeError("disk"))
        try:
            self.go()
        finally:
            X.log_result = real
        self.assertEqual(self.rows("result")[0]["verdict"], "FIX")

    # ---------------------------------------------------------------- locks

    def test_waits_for_the_workers_lock_then_reviews(self):
        self.put("a", "clean", 1000, pr=1)
        held = open(self.cfg["server"]["lock_file"], "a")
        fcntl.flock(held, fcntl.LOCK_EX)
        waited = []

        def sleep(s):
            waited.append(s)
            self.clock += s
            held.close()                                           # the day job ends
        self.assertEqual(self.go(sleep=sleep), "queue empty")
        self.assertEqual(waited, [30])
        self.assertEqual(self.rows("result")[0]["verdict"], "PASS")

    def test_a_day_job_gets_the_lock_between_two_reviews(self):
        self.put("a", "clean", 1000, pr=1)
        self.put("b", "clean", 2000, pr=2)
        got = []

        def sleep(s):                                              # the worker's tick in the gap
            self.clock += s
            with open(self.cfg["server"]["lock_file"], "a") as w:
                fcntl.flock(w, fcntl.LOCK_EX | fcntl.LOCK_NB)
                got.append(s)
        self.assertEqual(self.go(sleep=sleep), "queue empty")
        self.assertEqual(got, [90])
        self.assertEqual(len(self.rows("result")), 2)

    def test_a_busy_lock_until_the_deadline_starts_nothing(self):
        self.put("a", "clean", 1000, pr=1)
        with open(self.cfg["server"]["lock_file"], "a") as held:
            fcntl.flock(held, fcntl.LOCK_EX)
            self.assertEqual(self.go(at(0, 6, 50)), "window end: the worker's lock stayed busy")
        self.assertEqual(self.rows("start"), [])

    def test_no_review_beside_a_hand_started_review(self):
        self.put("a", "clean", 1000, pr=1)
        real = N.hand_review_running
        N.hand_review_running = lambda: True
        try:
            self.assertEqual(self.go(at(0, 6, 50)), "window end: the worker's lock stayed busy")
        finally:
            N.hand_review_running = real
        self.assertEqual(self.prompts, [])

    def test_a_second_run_at_the_same_time_does_nothing(self):
        self.put("a", "clean", 1000, pr=1)
        os.makedirs(os.path.dirname(self.log))
        with open(self.log + ".lock", "a") as held:
            fcntl.flock(held, fcntl.LOCK_EX)
            self.assertEqual(self.go(), "busy: another night run is active")
        self.assertEqual(self.prompts, [])

    # ---------------------------------------------------------------- odd files

    def test_unreadable_and_other_tier_files_get_one_skip_line(self):
        with open(os.path.join(self.queue, "junk.json"), "w") as f:
            f.write("not json")
        self.put("c", "clean", 1000, pr=3, night_tier="critical")
        ok = self.put("ok", "clean", 3000, pr=4)
        self.go()
        self.go(at(0, 23, 10))
        self.assertEqual(sorted(r["why"].split()[0] for r in self.rows("skip")), ["night_tier", "unreadable"])
        self.assertEqual([r["file"] for r in self.rows("result")], [ok])

    def test_the_cited_files_go_into_the_night_job(self):
        e = {"label": "br-x", "head_sha": "a" * 40, "brief": "b", "output": "o",
             "sources": [{"name": "Cited files (at PR head x)", "text": "t"}]}
        self.assertEqual(N.job_for(e)["sources"], e["sources"])
        self.assertNotIn("sources", N.job_for(dict(e, sources=[])))

    def test_long_label_fits(self):
        e = {"label": "br-" + "x" * 61, "head_sha": "cd" * 20}
        self.assertTrue(X.LABEL_RE.match(N.night_label(e)))

    # ---------------------------------------------------------------- config, dates, show

    def test_config_checks(self):
        self.cfg["night_recheck"]["to"] = "08:00"
        self.save_cfg()
        with self.assertRaises(X.ConfigError):
            self.cfgl()
        self.cfg["night_recheck"].update(to="07:30", max_attempts=0)
        self.save_cfg()
        with self.assertRaises(X.ConfigError):
            self.cfgl()

    def test_night_date(self):
        cfg = self.cfgl()
        self.assertEqual(N.night_date(cfg, at(-1, 23, 30)), D)
        self.assertEqual(N.night_date(cfg, at(0, 3, 0)), D)

    def test_show(self):
        self.put("a", "clean", 1000, pr=1)
        self.go()
        out = io.StringIO()
        with redirect_stdout(out):
            self.assertEqual(N.main(["show", "--night", D], config_path=self.cfg_path), 0)
        self.assertEqual([json.loads(ln)["kind"] for ln in out.getvalue().splitlines()],
                         ["night", "start", "result", "end"])
        with redirect_stdout(io.StringIO()):
            self.assertEqual(N.main(["show", "--night", "2026-11-01"], config_path=self.cfg_path), 1)
        os.chmod(self.log, 0)
        with redirect_stdout(io.StringIO()):
            self.assertEqual(N.main(["show", "--night", D], config_path=self.cfg_path), 2)
        os.chmod(self.log, 0o600)

    # ---------------------------------------------------------------- Mac side

    def lines(self, ended=True):
        rows = [{"kind": "night", "night": D, "pool": "p0"},
                {"kind": "start", "night": D, "file": "a.json", "sha": "s", "attempt": 1},
                {"kind": "result", "night": D, "file": "a.json", "sha": "s", "verdict": "PASS", "pr": 1}]
        rows += [{"kind": "end", "night": D, "why": "queue empty", "pool": "p1"}] if ended else []
        return "".join(json.dumps(r) + "\n" for r in rows)

    def pull(self, stdout, when, rc=0, night=D):
        def run(cmd, **kw):
            self.cmd = cmd
            return subprocess.CompletedProcess(cmd, rc, stdout, "")
        out = io.StringIO()
        with redirect_stdout(out):
            code = P.main(["--repo", self.tmp, "--night", night], config_path=self.cfg_path, run=run,
                          now=dt.datetime.fromtimestamp(when, VIE))
        return code, out.getvalue()

    def filed(self, night=D):
        return os.path.join(self.tmp, "raw", "reports", "night-recheck", f"{night}.md")

    def test_pull_files_once_after_the_night(self):
        code, out = self.pull(self.lines(), at(0, 7, 0))
        self.assertIn("not filed yet", out)
        self.assertEqual(self.cmd[-2:], ["--night", D])
        self.assertFalse(os.path.exists(self.filed()))
        code, out = self.pull(self.lines(), at(0, 7, 31))
        self.assertEqual(code, 0)
        self.assertIn(f"filed: raw/reports/night-recheck/{D}.md", out)
        self.assertIn("1 re-checked (1 PASS", open(self.filed()).read())
        code, out = self.pull("changed", at(0, 9, 0))
        self.assertIn("already filed", out)                        # raw/ is never edited
        self.assertIn("1 PASS", open(self.filed()).read())
        self.assertFalse([n for n in os.listdir(os.path.dirname(self.filed())) if n.endswith(".tmp")])

    def test_pull_without_end_line_waits_past_the_service_limit(self):
        self.assertIn("not filed yet", self.pull(self.lines(ended=False), at(0, 10, 10))[1])
        code, out = self.pull(self.lines(ended=False), at(0, 10, 31))
        self.assertIn("filed:", out)
        self.assertIn("no end line (killed)", open(self.filed()).read())

    def test_pull_waits_for_every_run_of_the_night(self):
        second = json.dumps({"kind": "night", "night": D}) + "\n"
        self.assertIn("not filed yet", self.pull(self.lines() + second, at(0, 8, 0))[1])
        self.assertFalse(os.path.exists(self.filed()))

    def test_pull_on_the_night_the_clocks_go_forward(self):
        spring = "2026-03-29"                                      # 23:05 CET + 10 h = 10:05 CEST
        rows = self.lines(ended=False).replace(D, spring)
        when = lambda h, m: dt.datetime(2026, 3, 29, h, m, tzinfo=VIE)  # noqa: E731
        self.assertIn("not filed yet", self.pull(rows, when(10, 5).timestamp(), night=spring)[1])
        self.assertIn("filed:", self.pull(rows, when(10, 31).timestamp(), night=spring)[1])

    def test_pull_catches_up_earlier_nights(self):
        asked = []

        def run(cmd, **kw):
            asked.append(cmd[-1])
            return subprocess.CompletedProcess(cmd, 0, self.lines(), "")
        out = io.StringIO()
        with redirect_stdout(out):
            code = P.main(["--repo", self.tmp], config_path=self.cfg_path, run=run,
                          now=dt.datetime.fromtimestamp(at(0, 8, 0), VIE))
        self.assertEqual(code, 0)
        early = [(B - dt.timedelta(days=n)).isoformat() for n in (2, 1)]
        self.assertEqual(asked, early + [D])
        self.assertEqual(len(out.getvalue().strip().splitlines()), 3)

    def test_pull_errors(self):
        self.assertEqual(self.pull("", at(0, 8, 0), rc=1)[0], 1)
        self.assertEqual(self.pull("", at(0, 8, 0), rc=255)[0], 2)
        self.assertEqual(self.pull("{broken\n", at(0, 8, 0))[0], 2)
        self.assertFalse(os.path.exists(self.filed()))


if __name__ == "__main__":
    import unittest
    unittest.main()
