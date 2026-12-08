#!/usr/bin/python3 -I
"""night_recheck.py: the analyzer's night re-check of day-mode merges (the owner, 15 Nov 2026:
"light reviews by day, thorough at night"; simpler shape, the owner 20 Nov 2026:
briefs/2026-11-20-night-recheck-simpler-design.md).

Summary: every day PASS of the merge gate that needs a night re-check leaves a
queue file (*Warteschlange*) in `critic.night_queue` (since 25 Nov 2026: MEDIUM and above off the
important list, re-checked by the strict critic, Opus; older entries say strict = Grok A + B).
Once a night, xreview-night.timer starts `night_recheck.py run`: ONE process that reviews those
files with the entry's `night_tier`, oldest first, under a label of its own (`night-<label>-<head12>`), with the day's "uncertain" findings
as the author's notes, until `night_recheck.to`. What happened goes into one append-only log
(config `night_recheck.log`, `~/.local/state/xreview/night-recheck.jsonl`; JSON lines): a `start` line before each review and a `result` line after.
A file counts as done when the log has a verdict for its name plus the sha256 of its content;
files are never moved. A start without a result (the process was killed) is one failed attempt;
each file version gets at most `max_attempts`. A FIX or STOP is a finding against merged code:
written down only. This script never changes code, merges, rolls back or sends anything.

  night_recheck.py run               the timer's job (one per night)
  night_recheck.py show --night D    print night D's log lines (D = the morning, YYYY-MM-DD)

Python 3 standard library only.
"""

from __future__ import annotations

import argparse
import datetime as dt
import fcntl
import hashlib
import json
import os
import stat
import sys
import time
from zoneinfo import ZoneInfo

HERE = os.path.dirname(os.path.realpath(__file__))
sys.path.insert(0, HERE)

import xreview_lib as X  # noqa: E402

TIER = "strict"   # entries from before 25 Nov 2026 have night_tier strict (Grok A + B)


def warn(msg):
    print(f"night_recheck: {msg}", file=sys.stderr)


# ------------------------------------------------------------------------------------- time

def night_date(cfg: dict, t: float) -> str:
    """The night a moment belongs to, named by its morning."""
    nr = cfg["night_recheck"]
    local = dt.datetime.fromtimestamp(t, ZoneInfo(cfg["night"]["tz"]))
    a, b = X.hhmm(nr["from"]), X.hhmm(nr["to"])
    m = local.hour * 60 + local.minute
    day = local.date() + dt.timedelta(days=1) if a > b and m >= a else local.date()
    return day.isoformat()


def minutes_left(cfg: dict, t: float) -> int:
    return X.span_len(X.local_minute(cfg, t), X.hhmm(cfg["night_recheck"]["to"]))


def in_window(cfg: dict, t: float) -> bool:
    nr = cfg["night_recheck"]
    return X.in_span(X.local_minute(cfg, t), X.hhmm(nr["from"]), X.hhmm(nr["to"]))


def window_end(cfg: dict) -> str:
    nr = cfg["night_recheck"]
    return f"window end: less than {nr['min_minutes_to_start']} min before {nr['to']}"


def too_late(cfg: dict, t: float) -> bool:
    """No new review: outside the window, or less than min_minutes_to_start before `to`."""
    return not in_window(cfg, t) or minutes_left(cfg, t) < cfg["night_recheck"]["min_minutes_to_start"]


# ------------------------------------------------------------------------------------- log

def load_log(path: str) -> list:
    """All log lines as dicts. A missing log is empty; a broken line (a write cut by a kill)
    is skipped. Any other read error raises (the run stops)."""
    try:
        with open(path, encoding="utf-8") as f:
            text = f.read()
    except FileNotFoundError:
        return []
    rows = []
    for ln in text.splitlines():
        try:
            row = json.loads(ln)
        except ValueError:
            continue
        if isinstance(row, dict):
            rows.append(row)
    return rows


def append(path: str, row: dict) -> None:
    """One line, one write, flushed to disk before the next step."""
    os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
    try:
        os.write(fd, (json.dumps(row, sort_keys=True) + "\n").encode("utf-8"))
        os.fsync(fd)
    finally:
        os.close(fd)


# ------------------------------------------------------------------------------------ queue

def queue_files(cfg: dict) -> list:
    """Queue file names, oldest first (name breaks ties). Dot files and folders skipped."""
    d = cfg["critic"]["night_queue"]
    try:
        names = os.listdir(d)
    except FileNotFoundError:
        return []

    def key(n):
        try:
            return (os.lstat(os.path.join(d, n)).st_mtime, n)
        except OSError:
            return (float("inf"), n)
    return sorted((n for n in names if n.endswith(".json") and not n.startswith(".")
                   and os.path.isfile(os.path.join(d, n))), key=key)


def read_bytes(path: str, max_bytes: int):
    """A plain file, not a link, at most max_bytes. None = unusable."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | getattr(os, "O_NONBLOCK", 0))
    except OSError:
        return None
    with os.fdopen(fd, "rb") as f:
        st = os.fstat(f.fileno())
        if not stat.S_ISREG(st.st_mode) or st.st_size > max_bytes:
            return None
        data = f.read(max_bytes + 1)
    return data if len(data) <= max_bytes else None


def read_entry(data: bytes):
    """A queue file's bytes as one JSON object with the fields a review needs. None = unusable."""
    try:
        e = json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return None
    ok = isinstance(e, dict) and all(isinstance(e.get(k), str) and e[k].strip()
                                     for k in ("label", "head_sha", "brief", "output"))
    return e if ok else None


def night_label(entry: dict) -> str:
    return f"night-{entry['label'][:45]}-{entry['head_sha'][:12]}"


def uncertain_text(entry: dict) -> str | None:
    items = [f for f in entry.get("uncertain") or [] if isinstance(f, dict)]
    if not items:
        return None
    lines = ["The day review (one Claude agent) passed this change and was unsure about these "
             "points. Check them first, then review the whole change:"]
    lines += [f"- {f.get('kind', '?')} {f.get('where', '?')}: {f.get('text', '')}" for f in items]
    return "\n".join(lines)


def job_for(entry: dict) -> dict:
    tier = entry.get("night_tier", TIER)
    job = {"type": "review", "tier": tier, "label": night_label(entry),
           "round": 1, "brief": entry["brief"], "output": entry["output"],
           "tests": entry.get("tests") if isinstance(entry.get("tests"), str) else None,
           "head_sha": entry["head_sha"] if X.HEAD_SHA_RE.match(entry["head_sha"]) else None,
           "built_by": entry.get("built_by")}
    if tier == X.CRITIC:
        job["strength"] = "strict"   # the owner, 25 Nov 2026: the night re-check uses the Opus critic
    else:
        job["passes"] = list(X.PASSES)
    if entry.get("sources"):   # the cited files the day review saw (a bad shape: check_input refuses)
        job["sources"] = entry["sources"]
    notes = uncertain_text(entry)
    if notes:
        job["answers"] = notes
    return job


def next_file(cfg: dict, night: str, tried: set):
    """The oldest queue file version without a decision: (name, sha, entry), or None. Files that
    can never be reviewed, and versions out of attempts, get one log line each (decided)."""
    nr, log = cfg["night_recheck"], cfg["night_recheck"]["log"]
    rows = load_log(log)
    decided = {(r.get("file"), r.get("sha")) for r in rows
               if r.get("kind") in ("skip", "given_up")
               or (r.get("kind") == "result" and r.get("verdict") in X.VERDICTS)}
    starts = {}
    for r in rows:
        if r.get("kind") == "start":
            k = (r.get("file"), r.get("sha"))
            starts[k] = starts.get(k, 0) + 1
    for name in queue_files(cfg):
        if name in tried:   # each file at most once per run
            continue
        data = read_bytes(os.path.join(cfg["critic"]["night_queue"], name), cfg["server"]["max_input_bytes"])
        sha = hashlib.sha256(data).hexdigest() if data is not None else None
        key = (name, sha)
        if key in decided:
            continue
        base = {"night": night, "file": name, "sha": sha, "at": time.time()}
        if starts.get(key, 0) >= nr["max_attempts"]:
            append(log, {**base, "kind": "given_up", "attempts": starts[key]})
            continue
        entry = read_entry(data) if data is not None else None
        if entry is None:
            append(log, {**base, "kind": "skip", "why": "unreadable or not a queue entry"})
            continue
        if entry.get("night_tier", TIER) not in X.NIGHT_TIERS:
            append(log, {**base, "kind": "skip", "why": f"night_tier {entry.get('night_tier')!r}: only critic or strict"})
            continue
        return name, sha, entry, starts.get(key, 0) + 1
    return None


# ------------------------------------------------------------------------------------ brakes

def pool_brake(cfg: dict, now: float) -> str | None:
    """The pool rule, with headroom left for the day: stop when the strict model's pool
    estimate is at or above its stop minus pool_headroom_pct."""
    model = X.night_model(cfg, cfg["tiers"][TIER]["model"], now)
    readings = X.pool_readings(cfg, now)
    problem = X.pool_problem(cfg, model, readings)
    if problem:
        return f"pool rule: {problem}"
    pool = cfg["models"][model]["pool"]
    if pool is None:
        return None
    limit = cfg["pools"][pool]["stop_pct"] - cfg["night_recheck"]["pool_headroom_pct"]
    if readings[pool] >= limit:
        return (f"pool rule: {pool} pool at {readings[pool]:.4g}% (estimate), the night stops at "
                f"{limit:g}% to leave room for the day")
    return None


def hand_review_running() -> bool:
    """True while an `xreview.py review --local` runs (one started by hand takes no lock).
    Reads /proc; without /proc (the Mac, the tests) it says False."""
    try:
        pids = [p for p in os.listdir("/proc") if p.isdigit()]
    except OSError:
        return False
    for p in pids:
        try:
            with open(f"/proc/{p}/cmdline", "rb") as f:
                args = f.read().split(b"\0")
        except OSError:
            continue
        if any(a.endswith(b"xreview.py") for a in args) and b"review" in args and b"--local" in args:
            return True
    return False


def take_lock(cfg: dict, now, sleep):
    """Wait for the worker's lock (server.lock_file), polling every lock_poll_s; while a
    hand-started review runs it waits too. Returns the held lock, or a line saying why not
    (the start deadline, min_minutes_to_start before `to`, came first: "lock stayed busy" only
    after at least one failed try)."""
    nr = cfg["night_recheck"]
    try:
        lock = open(cfg["server"]["lock_file"], "a")
    except OSError as e:
        return f"stopped: cannot open the worker's lock file ({e.strerror})"
    tried = False
    while True:
        if too_late(cfg, now()):
            lock.close()
            return "window end: the worker's lock stayed busy" if tried else window_end(cfg)
        tried = True
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            if not hand_review_running():
                return lock
            fcntl.flock(lock, fcntl.LOCK_UN)
        except OSError:
            pass
        sleep(nr["lock_poll_s"])


# ------------------------------------------------------------------------------------- run

def review_one(cfg, rules, night, name, sha, entry, attempt, calls) -> dict:
    """start line, the review, result line. Returns the result line."""
    log = cfg["night_recheck"]["log"]
    info = {"night": night, "file": name, "sha": sha, "pr": entry.get("pr"),
            "head_sha": entry.get("head_sha"), "day_label": entry.get("label")}
    append(log, {**info, "kind": "start", "attempt": attempt, "at": time.time()})
    try:
        keys = X.load_keys(cfg, warn)
        r = X.review(job_for(entry), cfg, keys, rules, calls=calls, keep_history=False)
    except Exception as e:   # fail closed: FAILED, the file stays undecided
        r = X.internal_failure(job_for(entry), e)
    if r["verdict"] == "STOP" and not r.get("models"):   # a STOP no model gave is no finding
        r.update(verdict=X.FAILED, reason="round limit, no model ran")
    try:
        X.log_result(cfg, r, warn)   # reviews.jsonl: the pool estimate counts the spend
    except Exception as e:
        warn(f"review log not written ({type(e).__name__})")
    row = {**info, "kind": "result", "verdict": r["verdict"], "reason": r.get("reason"),
           "failure": r.get("failure"), "label": r.get("label"), "models": r.get("models") or [],
           "cost_usd": r.get("cost_usd") or 0.0, "duration_s": r.get("duration_s"),
           "summary": r.get("summary") or "", "findings": r.get("findings") or [],
           "uncertain": len(entry.get("uncertain") or []), "at": time.time()}
    append(log, row)
    return row


def loop(cfg, rules, night, now, calls, sleep) -> str:
    nr = cfg["night_recheck"]
    reviews, streak, tried, braked = 0, (None, 0), set(), None
    while True:
        pick = next_file(cfg, night, tried)
        if pick is None:
            return braked or "queue empty"
        if reviews >= nr["max_reviews"]:
            return f"cap: {nr['max_reviews']} reviews this night"
        if too_late(cfg, now()):
            return window_end(cfg)
        if reviews:   # a gap longer than the worker's tick, so a queued day job gets the lock
            sleep(nr["gap_after_review_s"])
            if too_late(cfg, now()):
                return window_end(cfg)
        lock = take_lock(cfg, now, sleep)
        if isinstance(lock, str):
            return lock
        name, sha, entry, attempt = pick
        # after the wait: the pools may have moved meanwhile; the critic (Claude) uses no pool, so
        # a Grok entry held back by the brake stays queued and later critic entries still run
        brake = pool_brake(cfg, now()) if entry.get("night_tier", TIER) == TIER else None
        if brake:
            lock.close()
            tried.add(name)
            braked = brake
            continue
        with lock:
            row = review_one(cfg, rules, night, name, sha, entry, attempt, calls)
        tried.add(name)
        reviews += 1
        if row["verdict"] in X.VERDICTS:
            streak = (None, 0)
            continue
        why = str(row["reason"] or "failed")
        if why == "pool rule":
            return f"pool rule: {row['failure']}"
        streak = (why, streak[1] + 1 if streak[0] == why else 1)
        if streak[1] >= nr["same_error_max"]:
            return f"same error {streak[1]} times in a row: {why}"


def run(cfg: dict, rules: str, now=time.time, calls=None, sleep=time.sleep) -> str:
    """The night's one process. Returns one line saying how it ended."""
    nr = cfg["night_recheck"]
    if not nr["enabled"]:
        return "off"
    if not in_window(cfg, now()):
        return "outside window"
    night, log = night_date(cfg, now()), nr["log"]
    try:
        os.makedirs(os.path.dirname(log), mode=0o700, exist_ok=True)
        me = open(log + ".lock", "a")
    except OSError as e:
        return f"stopped: log folder not usable ({e.strerror})"
    with me:
        try:
            fcntl.flock(me, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            return "busy: another night run is active"
        try:
            append(log, {"kind": "night", "night": night, "at": time.time(), "pool": X.status_line(cfg, now())})
            why = loop(cfg, rules, night, now, calls, sleep)
        except OSError as e:   # the log can't be read or written: stop, nothing is paid twice
            why = f"stopped: log not usable ({e.strerror})"
        try:
            append(log, {"kind": "end", "night": night, "at": time.time(), "why": why,
                         "pool": X.status_line(cfg, now())})
        except OSError:
            pass
        return why


def show(cfg: dict, night: str) -> int:
    """Exit 0 = lines printed, 1 = no line for that night, 2 = the log can't be read."""
    try:
        rows = [r for r in load_log(cfg["night_recheck"]["log"]) if r.get("night") == night]
    except OSError as e:
        print(f"night_recheck: log not readable ({e.strerror})", file=sys.stderr)
        return 2
    for r in rows:
        print(json.dumps(r, sort_keys=True))
    return 0 if rows else 1


# ------------------------------------------------------------------------------------ main

def main(argv=None, config_path=None, now=time.time, calls=None, sleep=time.sleep) -> int:
    ap = argparse.ArgumentParser(prog="night_recheck.py")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("run", help="the night's one process")
    sh = sub.add_parser("show", help="print one night's log lines")
    sh.add_argument("--night", required=True, help="YYYY-MM-DD, the morning")
    a = ap.parse_args(argv)
    try:
        cfg = X.load_config(config_path or os.path.join(HERE, "config.json"))
        with open(os.path.join(HERE, "prompt.md"), encoding="utf-8") as f:
            rules = f.read()
    except (X.ConfigError, OSError) as e:
        print(f"night_recheck: settings broken: {e}", file=sys.stderr)
        return 2
    if not cfg.get("night_recheck"):
        print("night_recheck: no night_recheck section in config.json", file=sys.stderr)
        return 2
    if a.cmd == "run":
        print(f"night_recheck: {run(cfg, rules, now=now, calls=calls, sleep=sleep)}")
        return 0
    try:
        dt.date.fromisoformat(a.night)
    except ValueError:
        print("night_recheck: --night must be YYYY-MM-DD", file=sys.stderr)
        return 2
    return show(cfg, a.night)


if __name__ == "__main__":
    sys.exit(main())
