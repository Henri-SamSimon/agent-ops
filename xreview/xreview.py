#!/usr/bin/env python3
"""xreview.py: the analyzer's command line (mechanics: README.md).

Summary: six commands (plus grant-store, grant-round's server half, and features, which the gate asks first). Exit codes everywhere: 0 PASS, 10 FIX, 20 STOP,
30 FAILED (the analyzer itself failed: no verdict; rerun it or the manager session decides, nobody
asks the owner).

  review   any output (code or not): python3 xreview/xreview.py review --tier light
           --label my-thing --round 1 --brief BRIEF.md --output OUT.md [--source FILE ...]
           [--tests TEST.log ...] [--answers ANSWERS.md] [--stage 1|2|3] [--passes A,B] [--local]
           [--record-dir REPO] [--built-by MODEL]. --tier may be left out when --built-by is
           given; the tier run is the highest of the two (BUILD-STRATEGY §6). Default: sent to the server worker over `ssh builder`;
           --local runs the passes in-process on this machine. Prints the two-line note, then
           the JSON answer.
  gate     before a merge (safe_merge.py calls it for every risk): gate --pr 57
           --risk LOW|MEDIUM|HIGH [--security] [--important] [--tier T] [--rework-round K]
           [--built-by MODEL]. Critic first (the owner, 25 Nov 2026): every PR, any risk, day or
           night, gets the critic (one fresh Claude agent, config "critic"): strict strength
           (Opus) for HIGH, --security, important work, a strict --tier or builder default,
           else light (Sonnet). Only important work (HIGH, --security, --important, or a diff
           touching important.paths) goes on to Grok at strict, and only after a critic PASS.
           By day a MEDIUM critic PASS outside the important list is queued for the critic's
           strict night re-check. Prints "review tier <critic|strict>" (the last stage that
           ran) on stderr, and "reviewed head <sha>" after a review.
           Rounds count per branch (the PR's head ref, label br-<branch>), so closing a PR and
           reopening the same branch keeps its rounds; older pr<N> rounds of that branch count too.
  grant-round  THE OWNER'S STEP, NEVER AN AGENT'S: grant-round --branch NAME | --label LABEL --reason
           "TEXT". Records one extra model round for that branch (gate) or review label (any
           other review, since 2 Dec 2026) on the server (append-only, dated, with the reason);
           the next run past a round-limit STOP uses it up. Asks the owner to type the name again;
           refuses without a terminal, so a job or agent can't run it.
           The owner's emergency tool only (27 Nov, 3 Dec 2026): no agent ever needs it and nobody
           asks him to use it. Without an unused grant the round judge decides inside the
           label's budget (config judge, xreview/judge.md): one fresh Claude judge answers
           round / redesign / park; safe_merge passes the tests
           evidence (--tests-passed-on).
  selftest the four samples against one model: selftest [--model M] [--local].
  submit   (server, builder): one job JSON on stdin -> inbox, waits for the worker's answer.
  status   (server): one line for the briefing: pool readings, stop %, GPT on/off, round judge.
  judge-log (server): the round judge's answers of the last --hours (default 24), one line
           each, and old auto-grant lines. "auto-grants" is the old name (an alias).
"""

import argparse
import getpass
import json
import os
import re
import secrets
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import xreview_lib as X  # noqa: E402

BUILT_BY_LINE = re.compile(r"^\s*\**Built-by:?\**\s*`?([A-Za-z0-9][A-Za-z0-9._-]{0,63})`?\s*$",
                           re.IGNORECASE | re.MULTILINE)
GATE_TESTS = ("safe_merge.py ran ALL test suites on this exact head commit, in one run, before "
              "calling this review; they all passed (it refuses to call the review otherwise).")


def warn(msg):
    print(f"xreview: {msg}", file=sys.stderr)


def submit(cfg, stdin, out=print, sleep=time.sleep, clock=time.time) -> int:
    srv = cfg["server"]
    data = stdin.read(srv["max_input_bytes"] + 1)
    try:
        job = json.loads(data)
    except ValueError:
        job = None
    if not isinstance(job, dict) or len(data) > srv["max_input_bytes"]:
        out(json.dumps(X.parse_result("")))
        return 1
    label = re.sub(r"[^A-Za-z0-9_-]", "", str(job.get("label") or job.get("type") or ""))[:40] or "job"
    job_id = f"{label}-{int(clock())}-{secrets.token_hex(3)}"
    X.write_inbox(srv["inbox"], job_id, job)
    answer = os.path.join(srv["outbox"], f"{job_id}.json")
    # Queue-aware: while other jobs are ahead in the queue, the wait doesn't count (up to
    # queue_max_s in all); wait_s starts once this job is next.
    start, deadline = clock(), None
    while True:
        if os.path.exists(answer):
            with open(answer, encoding="utf-8") as f:
                out(f.read().strip())
            X.remove_quietly(os.path.join(srv["inbox"], f"{job_id}.json"))
            return 0
        now = clock()
        if X.jobs_ahead(srv["inbox"], srv["outbox"], job_id) > 0:
            deadline = None
            if now - start > cfg["client"]["queue_max_s"]:
                warn("gave up: the review queue did not reach this job in time")
                break
        elif deadline is None:
            deadline = now + cfg["client"]["wait_s"]
        elif now > deadline:
            break
        sleep(5)
    X.remove_quietly(os.path.join(srv["inbox"], f"{job_id}.json"))
    out(json.dumps(X.parse_result("")))
    return 1


def run_local(job, cfg, calls=None) -> dict:
    """The same library code the server worker runs, in this process."""
    with open(os.path.join(HERE, "prompt.md"), encoding="utf-8") as f:
        rules = f.read()
    return X.handle(job, cfg, X.load_keys(cfg, warn), rules, calls=calls, warn=warn)


def run_remote(job, cfg, run) -> str:
    try:
        r = run(cfg["client"]["submit_cmd"], input=json.dumps(job), capture_output=True,
                text=True,
                timeout=cfg["client"]["queue_max_s"] + cfg["client"]["wait_s"] + 120)
        return r.stdout
    except (OSError, subprocess.TimeoutExpired) as e:
        warn(f"reviewer call failed: {type(e).__name__}")
        return ""


def worker_ready(cfg, run) -> bool:
    """Ask the server's worker what it understands before sending a gate job (fail closed: an
    older worker has no 'features' command, so the answer is missing)."""
    try:
        r = run(cfg["client"]["submit_cmd"][:-1] + ["features"], capture_output=True, text=True,
                timeout=120)
    except (OSError, subprocess.TimeoutExpired):
        return False
    have = (r.stdout or "").split()
    return getattr(r, "returncode", 1) == 0 and \
        all(f in have for f in ("history_labels", "critic", "night_only", "judge", "budget"))


def show(res, out, record_dir=None, with_json=True) -> int:
    out(res["note"])
    for f in res.get("findings") or []:
        out(f"- [{f.get('severity')}] {f.get('kind')} {f.get('where')}: {f.get('text')}"
            + (f" Fix: {f['fix']}" if f.get("fix") else ""))
    if with_json:
        out(json.dumps(res, sort_keys=True))
    rec = res.get("record")
    if record_dir and isinstance(rec, dict) and isinstance(rec.get("name"), str) \
            and isinstance(rec.get("text"), str):
        try:
            out(f"record: {X.write_record(record_dir, rec)}")
        except OSError as e:
            warn(f"record not written ({e.strerror})")
    return X.EXIT_CODES[res["verdict"]]


def read_file(path, limit):
    with open(path, encoding="utf-8") as f:
        text = f.read(limit + 1)
    if len(text) > limit:
        raise ValueError(f"{path} is larger than {limit} bytes")
    return text


def pick_tier(cfg, asked, built_by, floor, out) -> tuple:
    """(tier, reason, built_by): the highest of asked, risk floor and the builder's default."""
    bb = X.clean_built_by(built_by)
    if built_by and not bb:
        out(f"xreview: --built-by {built_by!r} is not a model id; ignored")
    tier, why = X.final_tier(cfg, asked, bb, floor)
    if asked and tier and tier != asked:
        out(f"xreview: tier {asked} raised to {tier} ({why}: {bb if why == 'built by' else floor})")
    return tier, why, bb


def review_cmd(args, cfg, run=subprocess.run, out=print, calls=None) -> int:
    lim = cfg["server"]["max_input_bytes"]
    if not args.tier and not args.built_by:
        out("xreview review: give --tier, --built-by or both")
        return X.EXIT_CODES[X.FAILED]
    tier, why, bb = pick_tier(cfg, args.tier, args.built_by, None, out)
    if tier is None:
        out("xreview review: give --tier, --built-by or both")
        return X.EXIT_CODES[X.FAILED]
    try:
        job = {"type": "review", "tier": tier, "stage": args.stage, "label": args.label,
               "built_by": bb, "tier_reason": why,
               "round": args.round, "brief": read_file(args.brief, lim),
               "output": read_file(args.output, lim),
               "sources": [{"name": p, "text": read_file(p, lim)} for p in args.source or []],
               "tests": "\n\n".join(f"== {p} ==\n{read_file(p, lim)}" for p in args.tests)
                        if args.tests else None,
               "answers": read_file(args.answers, lim) if args.answers else None}
    except (OSError, ValueError) as e:
        out(f"xreview review: cannot read the inputs: {e}")
        return X.EXIT_CODES[X.FAILED]
    if args.passes:   # strict always runs both passes; a subset is ignored with a note
        job["passes"] = [p.strip() for p in args.passes.split(",")]
    if getattr(args, "head_sha", None):
        job["head_sha"] = args.head_sha
    if getattr(args, "redesign", False):   # the one redesign's marker (README: The budget)
        job["redesign"] = True
    if getattr(args, "cite_repo", None):
        add_cited(job, cfg, args.cite_repo, args.head_sha or "HEAD", out)
    if args.local and tier == "critical" and (args.stage or 1) > 1:
        # stage order and rounds are guaranteed only by the server's history (owned by builder)
        res = X.failed_result(job, "critical stages 2 and 3 run only through the server worker, "
                                   "not --local", "local critical stage")
        return show(res, out, args.record_dir)

    def send(j):
        return run_local(j, cfg, calls) if args.local else X.parse_result(run_remote(j, cfg, run))

    if tier == "critical" and (args.stage or 1) > 1:
        # the chain's critic ran before stage 1; critical work is important, so a Grok stage
        # (3) follows the night rule like stage 1 (Fable, stage 2, is no Grok stage)
        later = dict(job, important=True)
        if getattr(args, "urgent", None):
            later["urgent"] = args.urgent
        return show(send(later), out, args.record_dir)
    # critic first (the owner, 25 Nov 2026); Grok only for important work, after a critic PASS
    imp = "critical tier" if tier == "critical" else \
        important_why(cfg, job["output"], marked=getattr(args, "important", False))
    critic = {k: v for k, v in job.items() if k not in ("passes", "stage")}
    critic.update(tier=X.CRITIC, strength=strength_for(tier, imp), tier_reason="critic first",
                  important=bool(imp))
    out(f"xreview: critic first ({critic['strength']}); "
        + (f"important ({imp}): Grok after a critic PASS" if imp
           else "not on the important list: the critic's verdict decides"))
    res = send(critic)
    if res["verdict"] != "PASS" or not imp:
        return show(res, out, args.record_dir)
    show(res, out, args.record_dir, with_json=False)   # one JSON answer: the deciding stage's
    grok = dict(job, tier=tier if tier == "critical" else "strict", tier_reason="important list",
                important=True,
                round=1)   # Grok's own count; the worker raises it from Grok's history
    if getattr(args, "urgent", None):
        grok["urgent"] = args.urgent   # by day only: one fast pass, at most urgent.max_per_day a day
    return show(send(grok), out, args.record_dir)


def add_cited(job, cfg, repo, sha, out, run=subprocess.run) -> None:
    """The files the diff cites, read at sha in repo, as one more read-only source (cited.py,
    brief 2026-11-17). Prints one line per cited path; never fails the review (any problem:
    no section, one line saying why)."""
    try:
        import cited as C   # only the Mac side needs it; the server worker runs without it
        if sha == "HEAD":
            r = run(["git", "-C", repo, "rev-parse", "--verify", "HEAD^{commit}"],
                    capture_output=True, text=True, timeout=60)
            sha = r.stdout.strip() if r.returncode == 0 else sha
        room = C.prompt_room(cfg, job["brief"], job["output"], job.get("tests"),
                             job.get("answers"), *[s["text"] for s in job.get("sources") or []])
        got = C.collect(job["output"], repo, sha, cfg["cited"], room, run=run,
                        diff_files=X.diff_paths(job["output"]))
    except Exception as e:   # noqa: BLE001  context only: any problem = no section, one line
        out(f"xreview: cited files left out ({type(e).__name__})")
        return
    for line in got["notes"]:
        out(f"xreview: cited {line}")
    if got["source"]:
        job.setdefault("sources", []).append(got["source"])


def selftest_cmd(args, cfg, run=subprocess.run, out=print, calls=None) -> int:
    job = {"type": "selftest", "model": args.model}
    if args.local:
        res = run_local(job, cfg, calls)
    else:
        try:
            res = json.loads(run_remote(job, cfg, run) or "")
        except ValueError:
            res = {}
    out(json.dumps(res, sort_keys=True))
    return 0 if isinstance(res, dict) and res.get("ok") is True else X.EXIT_CODES[X.FAILED]


def gh(args, run):
    r = run(["gh"] + args, capture_output=True, text=True, timeout=120)
    if r.returncode != 0:
        raise RuntimeError(f"gh {' '.join(args[:2])} failed: {r.stderr.strip()[:200]}")
    return r.stdout


# one copy in the lib (the worker's round judge reads the same paths)
diff_paths, touches = X.diff_paths, X.touches


def important_why(cfg, output, security=False, risk=None, marked=False):
    """Why this work is on the important list (the owner, 25 Nov 2026: "important list is complete"),
    or None. The list: HIGH or security; the paths in important.paths (safety rules, the gate,
    the analyzer, the notes app's desk lock and memory store, money, messages, deletion, deploys); and
    work the caller marks --important (a server deploy that is no diff)."""
    if security:
        return "security"
    if risk == "HIGH":
        return "HIGH risk"
    if marked:
        return "marked --important"
    if not X.diff_headers_ok(output):   # a path with a space or a quoted name: fail closed
        return "a diff header can't be parsed"
    hit = touches(diff_paths(output), cfg["important"]["paths"])
    return f"touches {', '.join(hit[:3])}" if hit else None


def strength_for(tier, important) -> str:
    """The critic's model: Opus (strict) for important work and strict or critical tiers, else
    Sonnet (light). The owner: "critic model exactly"."""
    return "strict" if important or tier in ("strict", "critical") else "light"


def judge_evidence(args, head) -> dict:
    """What the worker's round judge needs from this side: the head safe_merge ran every suite
    on (--tests-passed-on). Sent only when it is this exact head."""
    return {"tests_passed_on": head} if getattr(args, "tests_passed_on", None) == head else {}


def send_gate_job(job, cfg, run, out, older) -> dict:
    res = X.parse_result(run_remote(job, cfg, run))
    if res["verdict"] != X.FAILED and res.get("history_labels_read") != older:
        # an older worker ignores history_labels: the branch's pr<N> rounds would not count
        res = X.parse_result("")
        out("xreview gate: the worker did not read the branch's older rounds (deploy the new "
            "worker first)")
    return res


def gate(args, cfg, run=subprocess.run, out=print, now=time.time) -> int:
    mapped = "strict" if args.security else X.RISK_TIER.get(args.risk)
    asked = getattr(args, "tier", None)
    if asked and mapped and X.TIERS.index(asked) < X.TIERS.index(mapped):
        # the tier may never be lower than the risk mapping (HIGH / security = at least strict)
        out(f"xreview gate: --tier {asked} is below the risk mapping; using {mapped}")
    view = ["pr", "view", str(args.pr), "--json", "title,body,headRefOid,headRefName"]
    try:
        pr = json.loads(gh(view, run))
        label = X.branch_label(pr.get("headRefName"))
        # rounds count per branch; the branch's PRs from before that (pr<N> labels) count too
        same = json.loads(gh(["pr", "list", "--head", pr["headRefName"], "--state", "all",
                              "--limit", "51", "--json", "number"], run))
        if not isinstance(same, list) or not all(isinstance(x, dict) and isinstance(
                x.get("number"), int) for x in same):
            raise ValueError("gh pr list gave no PR numbers")
        nums = {x["number"] for x in same}
        # fail closed: a short list would drop older rounds (this PR must be in it, <= 50 PRs)
        if args.pr not in nums or len(same) > 50:
            raise ValueError(f"gh pr list for the branch does not show PR {args.pr}, or shows "
                             "more than 50 PRs")
        older = sorted(f"pr{n}" for n in nums)
        built_by = getattr(args, "built_by", None)
        if not built_by:
            m = BUILT_BY_LINE.search(pr.get("body") or "")
            built_by = m.group(1) if m else None
        tier, why, bb = pick_tier(cfg, asked, built_by, mapped, out)
        diff = gh(["pr", "diff", str(args.pr)], run)
        # gh pr diff can't take a commit: re-read the head and refuse if it moved meanwhile.
        head_after = json.loads(gh(view, run)).get("headRefOid")
        if not pr.get("headRefOid") or head_after != pr["headRefOid"]:
            out("xreview gate: the PR head is unknown or changed while reading the diff; run again")
            return X.EXIT_CODES[X.FAILED]
        if args.spec:
            with open(args.spec, encoding="utf-8") as f:
                spec = f.read()
        else:
            spec = f"# {pr.get('title') or ''}\n\n{pr.get('body') or ''}"
    except (RuntimeError, OSError, ValueError) as e:
        out(f"xreview gate: cannot collect the PR: {e}")
        return X.EXIT_CODES[X.FAILED]
    if not worker_ready(cfg, run):
        out("xreview gate: the server's worker is older than this gate (no history_labels, "
            "critic, night_only, judge or budget feature); deploy the new worker first. Nothing "
            "was sent.")
        return X.EXIT_CODES[X.FAILED]
    imp = important_why(cfg, diff, args.security, args.risk, getattr(args, "important", False))
    strength = strength_for(tier, imp)
    base = {"type": "gate", "label": label, "history_labels": older,
            "round": args.rework_round + 1, "built_by": bb, "risk": args.risk,
            "brief": spec, "output": diff, "tests": GATE_TESTS, "pr": args.pr,
            "head_sha": pr["headRefOid"]}
    # the files the diff cites, from this checkout's copy of the head commit (safe_merge runs
    # the gate inside the PR worktree; elsewhere git finds no such commit and nothing is added)
    add_cited(base, cfg, os.getcwd(), pr["headRefOid"], out)
    ev = judge_evidence(args, pr["headRefOid"])
    if ev:
        base["judge_evidence"] = ev
    if getattr(args, "redesign", False):
        base["redesign"] = True
    critic = dict(base, tier=X.CRITIC, strength=strength, tier_reason="critic first",
                  important=bool(imp))
    if not imp and args.risk != "LOW" and not X.in_night(cfg, now()):
        # The owner, 25 Nov 2026: day merges MEDIUM and above get a night re-check, by the strict
        # critic (Grok stays for the important list)
        critic["night_tier"] = X.CRITIC
    out(f"xreview gate: critic first ({strength}); "
        + (f"important ({imp}): Grok strict after a critic PASS" if imp
           else "not on the important list: the critic's verdict decides"))
    res, final = send_gate_job(critic, cfg, run, out, older), X.CRITIC
    if res["verdict"] == "PASS" and imp:
        show(res, out, getattr(args, "record_dir", None), with_json=False)
        # Grok counts its own rounds: round 1, raised by the worker from Grok's own history
        grok = dict(base, tier="strict", tier_reason="important list", round=1, important=True)
        if getattr(args, "urgent", None):
            grok["urgent"] = args.urgent   # by day the manager's call; at night it changes nothing
        res = send_gate_job(grok, cfg, run, out, older)
        final = "strict"
    print(f"review tier {final}", file=sys.stderr)
    code = show(res, out, getattr(args, "record_dir", None), with_json=False)
    if code == X.EXIT_CODES["PASS"]:
        # the review may take an hour: a push meanwhile must not ride on this answer
        try:
            head_now = json.loads(gh(view, run)).get("headRefOid")
        except (RuntimeError, OSError, ValueError):
            head_now = None
        if head_now != pr["headRefOid"]:
            out("xreview gate: the PR head changed during the review; run again")
            return X.EXIT_CODES[X.FAILED]
    print(f"reviewed head {pr['headRefOid']}", file=sys.stderr)
    return code


def grant_round(args, cfg, run=subprocess.run, out=print, ask=input, tty=None) -> int:
    """The owner's step: one extra round for a branch, recorded on the server (grant-store)."""
    tty = sys.stdin.isatty() and sys.stdout.isatty() if tty is None else tty
    if not tty:
        out("xreview grant-round: this is the owner's step, not an agent's or a job's. The owner: run it "
            "yourself in a terminal.")
        return 2
    branch, plain = getattr(args, "branch", None), getattr(args, "label", None)
    try:   # --branch for the merge gate, --label for any other review (the owner, 2 Dec 2026)
        if (branch is None) == (plain is None):
            raise ValueError
        label = X.branch_label(branch) if plain is None else X.plain_label(plain)
    except ValueError:
        out("xreview grant-round: give --branch NAME (merge gate) or --label LABEL (any other "
            "review, not br-... or pr<N>)")
        return 2
    name, what = (branch, "branch") if plain is None else (plain, "label")
    reason = " ".join((args.reason or "").split())
    if not reason or len(reason) > X.GRANT_REASON_MAX:
        out(f"xreview grant-round: --reason must be 1-{X.GRANT_REASON_MAX} characters")
        return 2
    out(f"One extra analyzer round for {what} {name} (history label {label}).")
    out(f"Reason: {reason}")
    try:
        again = ask(f"Type the {what} name again to confirm: ")
    except EOFError:
        again = ""
    if again.strip() != name:
        out("xreview grant-round: not confirmed, nothing recorded")
        return 2
    job = {what: name, "reason": reason, "by": getpass.getuser()}
    cmd = cfg["client"]["submit_cmd"][:-1] + ["grant-store"]
    try:
        r = run(cmd, input=json.dumps(job), capture_output=True, text=True, timeout=120)
    except (OSError, subprocess.TimeoutExpired) as e:
        out(f"xreview grant-round: server not reached ({type(e).__name__}); nothing recorded")
        return 1
    if r.returncode != 0:
        out(f"xreview grant-round: the server refused: {(r.stdout or r.stderr).strip()[:300]}")
        return 1
    out(f"recorded: {r.stdout.strip()}")
    return 0


def grant_store(cfg, stdin, out=print) -> int:
    """Server half of grant-round: one grant JSON on stdin -> one line in the grant record."""
    try:
        job = json.loads(stdin.read(4096))
        if not isinstance(job, dict):
            raise ValueError("not an object")
        entry = X.add_grant(cfg, job.get("branch"), job.get("reason"), job.get("by"),
                            label=job.get("label"))
    except (ValueError, OSError) as e:
        out(f"grant not recorded: {e}")
        return 1
    out(json.dumps(entry, sort_keys=True))
    return 0


def judge_log_cmd(cfg, hours, out=print, now=time.time) -> int:
    """For the morning "t": every round judge answer of the last `hours` (from reviews.jsonl)
    and every old auto-grant line, one line each, or "no judge answers". Exit 1 when the log or
    a grant record can't be read."""
    since = now() - hours * 3600
    rows, problem = X.judge_answers_since(cfg, since)
    found, problems = X.auto_grants_since(cfg, since)
    for row in rows:
        out(X.judge_line(row))
    for g in found:
        out(X.auto_grant_line(g))
    if not rows and not found:
        out(f"no judge answers in the last {hours:g} h")
    for p in ([problem] if problem else []) + problems:
        out(f"problem: {p}")
    return 1 if problem or problems else 0


def main(argv=None, config_path=None, run=subprocess.run, calls=None) -> int:
    p = argparse.ArgumentParser(description="xreview: the analyzer (see the file header)")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("submit", help="server, builder: job JSON on stdin -> answer JSON")
    sub.add_parser("status", help="server: one status line for the briefing")
    sub.add_parser("features", help="server: what this worker understands (the gate asks first)")
    for name in ("judge-log", "auto-grants"):   # auto-grants: the old name, an alias
        jl = sub.add_parser(name, help="server: the round judge's answers of the last hours, "
                            "one line each")
        jl.add_argument("--hours", type=float, default=24.0)
    gr = sub.add_parser("grant-round", help="THE OWNER'S EMERGENCY STEP, never an agent's (no agent "
                        "ever needs it): one extra review round past a round-limit STOP",
                        description="the owner's step, never an agent's or a job's: records one extra "
                        "analyzer round for a branch, or a non-gate review label (append-only, "
                        "dated, with the reason) on the server. The next run of that branch or "
                        "label past a round-limit STOP may run exactly one more model round; "
                        "that round uses the grant up. Needs a terminal and asks to type the "
                        "name again.")
    who = gr.add_mutually_exclusive_group(required=True)
    who.add_argument("--branch", help="the PR's head branch (merge gate)")
    who.add_argument("--label", help="a review label (not br-... or pr<N>), e.g. box-sandbox-v4")
    gr.add_argument("--reason", required=True, help="why one more round (kept in the record)")
    sub.add_parser("grant-store", help="server: stores one grant sent by grant-round (stdin)")
    g = sub.add_parser("gate", help="review a PR before merging; exit code = verdict")
    g.add_argument("--pr", type=int, required=True)
    g.add_argument("--risk", choices=X.RISKS, required=True)
    g.add_argument("--security", action="store_true", help="security-relevant change (strict)")
    g.add_argument("--urgent", metavar="REASON",
                   help="the manager's call: by day one fast Grok pass for important work (at most "
                   "urgent.max_per_day a day); without it Grok runs only in the night window")
    g.add_argument("--important", action="store_true",
                   help="on the important list although no listed path changes (e.g. a deploy)")
    g.add_argument("--tier", choices=("quick", "light", "strict"),
                   help="raises the risk mapping (never lowers it)")
    g.add_argument("--spec", help="spec file (default: the PR title + description)")
    g.add_argument("--rework-round", type=int, default=0, help="0 = first review (round 1)")
    g.add_argument("--record-dir", help="repo checkout to write raw/system/xreview/<record>.md into")
    g.add_argument("--built-by", help="the builder's model id (default: a Built-by: line in the PR)")
    g.add_argument("--claude-review", help="accepted from safe_merge and not used here "
                   "(safe_merge checks the review itself)")
    g.add_argument("--tests-passed-on", help="safe_merge: the head every test suite passed on")
    g.add_argument("--redesign", action="store_true",
                   help="this head is the simpler design the round judge asked for: a fresh "
                   "round count and budget, once per label")
    r = sub.add_parser("review", help="review any output; exit code = verdict")
    r.add_argument("--tier", choices=X.TIERS, help="optional with --built-by; the higher one runs")
    r.add_argument("--built-by", help="the model that built the output, e.g. claude-opus-5-5")
    r.add_argument("--important", action="store_true",
                   help="on the important list (the notes app's desk lock or memory store, a deploy, ...): "
                   "Grok strict follows a critic PASS")
    r.add_argument("--urgent", metavar="REASON",
                   help="the manager's call: by day one fast Grok pass for important work")
    r.add_argument("--stage", type=int, choices=(1, 2, 3), help="critical only")
    r.add_argument("--passes", help="ignored: strict always runs both passes A and B")
    r.add_argument("--label", required=True)
    r.add_argument("--round", type=int, required=True, help="1 = first review")
    r.add_argument("--brief", required=True)
    r.add_argument("--output", required=True)
    r.add_argument("--source", action="append", help="a file the output relies on (repeatable)")
    r.add_argument("--tests", action="append",
                   help="a test run's output (repeatable; required for a PASS on code)")
    r.add_argument("--answers", help="the author's answers to earlier findings")
    r.add_argument("--head-sha", help="the commit the output comes from (recorded)")
    r.add_argument("--redesign", action="store_true",
                   help="this head is the simpler design the round judge asked for: a fresh "
                   "round count and budget, once per label (needs a new, full --head-sha); "
                   "the next rounds pass --round from 2 again")
    r.add_argument("--cite-repo", help="a git checkout: add the files the output cites, read at "
                   "--head-sha (default HEAD), as a read-only source (config cited)")
    r.add_argument("--local", action="store_true",
                   help="run here, not on the server worker (not for critical stages 2, 3)")
    r.add_argument("--record-dir", help="repo checkout to write raw/system/xreview/<record>.md into")
    s = sub.add_parser("selftest", help="the four samples against one model")
    s.add_argument("--model", help="default: the quick tier's model")
    s.add_argument("--local", action="store_true")
    args = p.parse_args(argv)
    cfg = X.load_config(config_path or os.path.join(HERE, "config.json"))
    if args.cmd == "submit":
        return submit(cfg, sys.stdin)
    if args.cmd == "grant-round":
        return grant_round(args, cfg, run)
    if args.cmd == "grant-store":
        return grant_store(cfg, sys.stdin)
    if args.cmd == "features":
        print(X.features_line())
        return 0
    if args.cmd in ("judge-log", "auto-grants"):
        return judge_log_cmd(cfg, args.hours)
    if args.cmd == "status":
        print(X.status_line(cfg, time.time()))
        return 0
    if args.cmd == "review":
        return review_cmd(args, cfg, run, calls=calls)
    if args.cmd == "selftest":
        return selftest_cmd(args, cfg, run, calls=calls)
    return gate(args, cfg, run)


if __name__ == "__main__":
    sys.exit(main())
