#!/usr/bin/env python3
"""night_pull.py: the Mac side of the analyzer's night re-check (brief 2026-11-16-night-recheck,
simpler shape: briefs/2026-11-20-night-recheck-simpler-design.md).

Summary: the server keeps one append-only log of the night re-checks
(night_recheck.py). The owner's first "t" of the day runs this script: it reads a night's log lines
from the server (read only, `night_recheck.show_cmd`), turns them into a short report and files
it once into `<repo>/raw/reports/night-recheck/YYYY-MM-DD.md` (the trace rule; the day's trace PR
commits it). It files a night only after `night_recheck.to` on its morning, and only once the
run's end line is there (or three hours after `to`, when a killed run's service is surely gone). It prints one line
per night with news ("In short: ..."). A file already in raw/ is never touched again.

  python3 xreview/night_pull.py --repo <ops-repo> [--night YYYY-MM-DD]

Without --night it does today and, quietly, the two nights before (if a `t` was missed).
Exit: 0 = line printed; 1 = no run that night; 2 = error (server, settings, a broken log line).
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import subprocess
import sys
import tempfile
from zoneinfo import ZoneInfo

HERE = os.path.dirname(os.path.realpath(__file__))
sys.path.insert(0, HERE)

import xreview_lib as X  # noqa: E402

CATCH_UP_NIGHTS = 3
# no end line three hours after `to`: the run was killed; file what is there. This must stay past
# xreview-night.service's TimeoutStartSec (23:05 + 10 h = 09:05 local; 08:05 when the clocks go
# back, 10:05 when they go forward), so no result can be written after the report is filed.
KILLED_AFTER_MIN = 180


def render(night: str, rows: list) -> str:
    results = [r for r in rows if r.get("kind") == "result"]
    done = {(r.get("file"), r.get("sha")) for r in results}
    killed = [r for r in rows if r.get("kind") == "start" and (r.get("file"), r.get("sha")) not in done]
    n = {v: sum(1 for r in results if r.get("verdict") == v) for v in ("PASS", "FIX", "STOP", X.FAILED)}
    skips = [r for r in rows if r.get("kind") in ("skip", "given_up")]
    begin = next((r for r in rows if r.get("kind") == "night"), {})
    end = next((r for r in reversed(rows) if r.get("kind") == "end"), None)
    cost = sum(r.get("cost_usd") or 0.0 for r in results)
    short = (f"In short: {n['PASS'] + n['FIX'] + n['STOP']} re-checked ({n['PASS']} PASS, "
             f"{n['FIX']} FIX, {n['STOP']} STOP), {n[X.FAILED] + len(killed)} failed, "
             f"{len(skips)} skipped or given up; est. ${cost:.2f}; "
             + (f"ended: {end.get('why')}" if end else "the run has no end line (killed)"))
    out = [f"# Analyzer night re-check, night to {night}", "", short, "",
           "What this is: every day-mode PASS (one Claude agent) is reviewed again at night at strict "
           "(Grok A + B). A FIX or STOP here is a finding against code that is already merged: the next "
           "daytime session turns a real one into a fix PR through the gate (or a rollback if a live "
           "check fails). Nothing was changed, merged or rolled back by this job.", ""]
    finds = [r for r in results if r.get("verdict") in ("FIX", "STOP")]
    if finds:
        out += ["## Findings against merged code", ""]
        for r in finds:
            out += [f"### {r['verdict']}: PR #{r.get('pr')} · head {str(r.get('head_sha'))[:12]} · {r.get('day_label')}", ""]
            if r.get("summary"):
                out += [r["summary"], ""]
            out += [f"- [{f.get('severity')}] {f.get('kind')} {f.get('where')}: {f.get('text')}"
                    + (f" Fix: {f['fix']}" if f.get("fix") else "")
                    for f in r.get("findings") or [] if isinstance(f, dict)] + [""]
    out += ["## Everything tonight (in order)", ""]
    lines = []
    for r in rows:
        k = r.get("kind")
        if k == "result":
            extra = f" ({r['reason']})" if r.get("reason") else ""
            lines.append(f"- {r.get('file')}: {r.get('verdict')}{extra}, PR #{r.get('pr')}, label "
                         f"{r.get('label')}, {', '.join(r.get('models') or []) or 'no model'}, "
                         f"${r.get('cost_usd') or 0.0:.3f}, {r.get('uncertain', 0)} uncertain from the day")
        elif k == "skip":
            lines.append(f"- {r.get('file')}: skipped, {r.get('why')}")
        elif k == "given_up":
            lines.append(f"- {r.get('file')}: given up after {r.get('attempts')} attempts")
    lines += [f"- {r.get('file')}: interrupted (attempt {r.get('attempt')}, counts as failed)" for r in killed]
    out += (lines or ["(none)"]) + ["", "## Pool", "", f"- at the start: {begin.get('pool', '(not read)')}",
                                    f"- at the end: {end.get('pool') if end else '(no end line)'}", ""]
    return "\n".join(out)


def pull_one(cfg, repo, night, run, now) -> tuple:
    """(exit code, line) for one night."""
    rel = f"raw/reports/night-recheck/{night}.md"
    path = os.path.join(repo, rel)
    if os.path.exists(path):
        return 0, f"night re-check {night}: already filed ({rel})"
    try:
        p = run(cfg["night_recheck"]["show_cmd"] + ["--night", night], capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.TimeoutExpired) as e:
        return 2, f"night re-check: server not reachable ({type(e).__name__})"
    if p.returncode == 1:
        return 1, f"night re-check {night}: no run that night (timer off, or not yet)"
    if p.returncode != 0:
        return 2, f"night re-check {night}: the server's show failed (exit {p.returncode})"
    try:
        rows = [json.loads(ln) for ln in p.stdout.splitlines() if ln.strip()]
    except ValueError:
        return 2, f"night re-check {night}: a log line is not JSON, not filed"
    text = render(night, rows)
    short = text.splitlines()[2]
    tz = ZoneInfo(cfg["night"]["tz"])
    to = cfg["night_recheck"]["to"]
    over = dt.datetime.combine(dt.date.fromisoformat(night), dt.time(int(to[:2]), int(to[3:])), tz)
    count = lambda k: sum(1 for r in rows if r.get("kind") == k)  # noqa: E731
    ended = count("end") >= count("night")   # every run of that night has ended
    if now < over or (not ended and now < over + dt.timedelta(minutes=KILLED_AFTER_MIN)):
        return 0, f"night re-check {night}: {short} (night not over, not filed yet)"
    os.makedirs(os.path.dirname(path), exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=f".{night}.", suffix=".md.tmp", dir=os.path.dirname(path))   # git-ignored
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(text)
    try:
        os.link(tmp, path)   # never overwrites: a file that appeared meanwhile stays
    except FileExistsError:
        return 0, f"night re-check {night}: already filed ({rel})"
    finally:
        os.unlink(tmp)
    return 0, f"night re-check {night}: {short} (filed: {rel})"


def main(argv=None, config_path=None, run=subprocess.run, now=None) -> int:
    ap = argparse.ArgumentParser(prog="night_pull.py")
    ap.add_argument("--repo", required=True, help="the ops checkout to file the report into")
    ap.add_argument("--night", help="YYYY-MM-DD, the morning (default: today plus the two nights before)")
    a = ap.parse_args(argv)
    try:
        cfg = X.load_config(config_path or os.path.join(HERE, "config.json"))
        tz = ZoneInfo(cfg["night"]["tz"])
        cfg["night_recheck"]["show_cmd"]
    except (X.ConfigError, KeyError, TypeError) as e:
        print(f"night re-check: settings broken ({e})")
        return 2
    repo = os.path.expanduser(a.repo)
    t = now or dt.datetime.now(tz)
    if a.night:
        try:
            dt.date.fromisoformat(a.night)
        except ValueError:
            print("night re-check: --night must be YYYY-MM-DD")
            return 2
        code, line = pull_one(cfg, repo, a.night, run, t)
        print(line)
        return code
    worst = 0
    for back in range(CATCH_UP_NIGHTS - 1, 0, -1):   # earlier nights first; quiet unless news
        code, line = pull_one(cfg, repo, (t.date() - dt.timedelta(days=back)).isoformat(), run, t)
        if code == 2 or "(filed:" in line:
            print(line)
        worst = max(worst, 2 if code == 2 else 0)
    code, line = pull_one(cfg, repo, t.date().isoformat(), run, t)
    print(line)
    return 2 if 2 in (worst, code) else code


if __name__ == "__main__":
    sys.exit(main())
