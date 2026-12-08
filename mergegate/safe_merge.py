#!/usr/bin/env python3
"""safe_merge.py: the only way to merge a PR in ops-repo (the owner, 4 Nov 2026).

Summary: a merge used to rest on judgment ("tests were green, I think"). On 4 Nov
a PR was merged although one test suite had failed on exactly that commit. This script turns the
rule into a check that fails closed (*im Zweifel geschlossen*): it merges only when

  1. the PR is open and targets main,
  2. the local checkout is clean and sits on exactly the PR's head commit (same hash),
  3. that commit already contains the latest main (the PR is up to date),
  4. every test suite in the repo (each `<folder>/tests`) passes on that commit, one run, in a
     fresh clone of exactly that commit, without the GitHub login (so a test can't merge itself),
  5. the second checker (`xreview/xreview.py gate`, called for every risk) says merge (exit 0)
     and names the last stage it ran: "critic" (one fresh Claude agent, every PR first) or
     "strict" (Grok after a critic PASS, for the important list: HIGH, security, important
     paths; the owner 25 Nov 2026; schema/BUILD-STRATEGY.md §6); "none" only from an older gate,
     and then accepted only for LOW without --security or --important; a review that ended
     with the critic (or the old day tier) is refused for HIGH, --security or --important,
  6. the PR's head is still the same commit after all of that,

and then merges with `gh pr merge --merge --match-head-commit <that hash>`, so GitHub refuses too
if anything moved. Any error, missing output or doubt = MERGE REFUSED (exit 1). A flaky suite
costs a rerun, never a bad merge. Every attempt is appended to ~/ops/logs/merges.log.

Usage:
  python3 <ops-repo>/mergegate/safe_merge.py --pr 101 --risk LOW --repo <PR worktree>
  python3 <ops-repo>/mergegate/safe_merge.py --pr 101 --risk HIGH [--security] \
      [--claude-review <file>] --repo <PR worktree>
The script always runs from the main checkout (kept on origin/main), never from the PR's own
copy, so a PR can't weaken the gate that merges it.
"""

import argparse
import datetime
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.realpath(__file__))
try:   # the numbers the owner may tune; missing or broken = every merge is refused (see safe_merge)
    with open(os.path.join(HERE, "config.json"), encoding="utf-8") as _f:
        CONFIG = json.load(_f)
except (OSError, ValueError):
    CONFIG = None
LOG = os.path.expanduser((CONFIG or {}).get("log_file", "~/ops/logs/merges.log"))
SANDBOX_PROFILE = os.path.join(HERE, "tests-sandbox.sb")
RUNNER = os.path.join(HERE, "run_tests.py")   # main's runner, never the PR's output parsing
REPO = ["?"]   # owner/name of main's repo, set at the start of safe_merge
RISKS = ["LOW", "MEDIUM", "HIGH"]


class Refused(Exception):
    pass


# every git call of the gate: no fsmonitor, no hooks (a planted config can't run code here)
NO_GIT_CODE = {"GIT_CONFIG_COUNT": "2", "GIT_CONFIG_KEY_0": "core.fsmonitor", "GIT_CONFIG_VALUE_0": "",
               "GIT_CONFIG_KEY_1": "core.hooksPath", "GIT_CONFIG_VALUE_1": "/dev/null", "GIT_PAGER": "cat"}


def sh(args, run, cwd, timeout=None, env=None, input=None):
    timeout = timeout or (CONFIG or {}).get("command_timeout_s", 300)
    if args and args[0] == "git":
        env = dict(env if env is not None else os.environ, **NO_GIT_CODE)
    kw = {"env": env} if env is not None else {}
    if input is not None:
        kw["input"] = input
    try:
        r = run(args, cwd=cwd, capture_output=True, text=True, timeout=timeout, **kw)
    except (OSError, subprocess.TimeoutExpired) as e:
        raise Refused(f"{args[0]} failed to run ({type(e).__name__})") from None
    return r


def must(args, run, cwd, what):
    r = sh(args, run, cwd)
    if r.returncode != 0:
        raise Refused(f"{what}: exit {r.returncode}")
    return (r.stdout or "").strip()


def pr_head(pr, run, cwd):
    return pr_info(pr, run, cwd)["headRefOid"]


def pr_info(pr, run, cwd):
    out = must(["gh", "pr", "view", str(pr), "--repo", REPO[0], "--json",
                "state,baseRefName,headRefOid,isDraft,body"],
               run, cwd, "gh pr view")
    try:
        d = json.loads(out)
    except ValueError:
        raise Refused("gh pr view: no JSON") from None
    if d.get("state") != "OPEN" or d.get("baseRefName") != "main" or d.get("isDraft"):
        raise Refused(f"PR not open against main (state {d.get('state')}, base {d.get('baseRefName')})")
    if len(d.get("headRefOid") or "") != 40:
        raise Refused("PR head commit unknown")
    return d


def declared_risk(body):
    """The highest level named after the word "risk" on the same line ("Risk: HIGH", "**Risk**:
    HIGH", "Risk level: HIGH", "… Risk — MEDIUM-HIGH" = HIGH); None when there is none. Unclear
    wording counts the higher level (fails closed)."""
    found = [m.upper() for rest in re.findall(r"\brisk\b([^\n]*)", body or "", re.I)
             for m in re.findall(r"\b(LOW|MEDIUM|HIGH)\b", rest, re.I)]
    return max(found, key=RISKS.index) if found else None


def suites(root):
    """Every `<dir>/tests` and `<dir>/<sub>/tests` (e.g. repairer/watchman/tests)."""
    found = []
    for d in sorted(os.listdir(root)):
        if d.startswith(".") or not os.path.isdir(os.path.join(root, d)):
            continue
        if os.path.isdir(os.path.join(root, d, "tests")):
            found.append(d)
        for s in sorted(os.listdir(os.path.join(root, d))):
            if not s.startswith(".") and s != "tests" and \
                    os.path.isdir(os.path.join(root, d, s, "tests")):
                found.append(f"{d}/{s}")
    return found


# git and the tests never see the user's git or gh config: no credential helper, no url rewrites
CLEAN_GIT = {"GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_SYSTEM": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}


def test_env(scratch):
    """No GitHub token and an empty gh config dir in the tests' environment. Only a first layer:
    a test could undo it; the wall is the sandbox (`tests-sandbox.sb`: no network, no writes
    outside the scratch folder, no reading of the gh login, ssh keys or keychains)."""
    env = {k: v for k, v in os.environ.items()
           if k not in ("GH_TOKEN", "GITHUB_TOKEN", "GH_ENTERPRISE_TOKEN", "GITHUB_ENTERPRISE_TOKEN")}
    ghdir, tmp = os.path.join(scratch, "gh-config"), os.path.join(scratch, "tmp")
    os.makedirs(ghdir, exist_ok=True)
    os.makedirs(tmp, exist_ok=True)
    env.update(CLEAN_GIT, GH_CONFIG_DIR=ghdir, TMPDIR=tmp)   # the sandbox allows writes only here
    return env


def github_main(run, cwd, repo):
    """main's commit as GitHub has it (not a local fetch a test could redirect)."""
    out = must(["gh", "api", f"repos/{repo}/git/ref/heads/main", "--jq", ".object.sha"],
               run, cwd, "gh api main")
    if not re.fullmatch(r"[0-9a-f]{40}", out):
        raise Refused("main's commit on GitHub unknown")
    return out


def fetch_pr(run, pr):
    """main and the PR's head into the main checkout's object store, once per gate run."""
    must(["git", "fetch", "-q", "origin", "main", f"+refs/pull/{pr}/head:refs/safe-merge/pr-{pr}"],
         run, MAIN, "git fetch (PR head)")


def fresh_clone(run, scratch, pr, sha, main_sha):
    """A new clone of exactly the PR's head, made from the main checkout's object store (after
    fetch_pr) before any PR code runs in it (git checks every object's hash on the way). Its index
    has no skip-worktree tricks and its config no url rewrites; ancestry is decided against
    GitHub's main."""
    os.makedirs(scratch, exist_ok=True)
    clone = os.path.join(scratch, "clone")
    env = dict(os.environ, **CLEAN_GIT)
    for args, what in (
            (["git", "clone", "-q", "--no-local", "--no-checkout", MAIN, clone], "git clone"),
            (["git", "-C", clone, "fetch", "-q", "--no-tags", MAIN, "+refs/remotes/origin/main:refs/src/main",
              f"+refs/safe-merge/pr-{pr}:refs/src/pr"], "git fetch (clone)"),
            (["git", "-C", clone, "cat-file", "-e", f"{main_sha}^{{commit}}"], "main's commit missing"),
            (["git", "-C", clone, "checkout", "-q", "--detach", sha], "git checkout (clone)")):
        if sh(args, run, scratch, env=env).returncode != 0:
            raise Refused(f"fresh clone: {what}")
    if sh(["git", "-C", clone, "merge-base", "--is-ancestor", main_sha, "HEAD"], run, scratch,
          env=env).returncode != 0:
        raise Refused("PR is not up to date with main (merge main in, then run again)")
    return clone


def git_dir_digest(clone):
    """sha256 over every file in the clone's .git except objects (config, hooks, index, refs)."""
    h = hashlib.sha256()
    top = os.path.join(clone, ".git")
    for d, dirs, files in os.walk(top):
        dirs[:] = sorted(x for x in dirs if not (d == top and x == "objects"))   # walk in order
        for f in sorted(files):
            p = os.path.join(d, f)
            h.update(p[len(top):].encode())
            if not os.path.islink(p):
                with open(p, "rb") as fh:
                    h.update(fh.read())
    return h.hexdigest()


def clone_intact(run, clone, sha, digest):
    # the sandbox forbids writes into .git; check anyway BEFORE running git there, so a planted
    # config/hook/fsmonitor can never run outside the sandbox
    if git_dir_digest(clone) != digest:
        raise Refused("the tests changed the clone they ran in (.git)")
    env = dict(os.environ, **CLEAN_GIT)
    safe = ["-c", "core.fsmonitor=", "-c", "core.hooksPath=/dev/null"]
    for args in (["git", "-C", clone] + safe + ["status", "--porcelain"],
                 ["git", "-C", clone] + safe + ["rev-parse", "HEAD"],
                 ["git", "-C", clone] + safe + ["ls-files", "-v"]):
        r = sh(args, run, clone, env=env)
        sub = args[7]
        if r.returncode != 0:
            raise Refused(f"git {sub} (clone): exit {r.returncode}")
        out = (r.stdout or "").strip()
        if (sub == "status" and out) or (sub == "rev-parse" and out != sha) or \
                (sub == "ls-files" and re.search(r"^([a-z]|S) ", out, re.M)):
            raise Refused("the tests changed the clone they ran in")


def sandboxed(cmd, scratch):
    """The PR's tests run as this user, so the environment is no wall; the macOS sandbox is
    (second checker, #104 round 4). Fails closed when sandbox-exec or the profile is missing."""
    tool = CONFIG["sandbox"]
    if not (os.access(tool, os.X_OK) and os.path.isfile(SANDBOX_PROFILE)):
        raise Refused("test sandbox missing (sandbox-exec or tests-sandbox.sb)")
    return [tool, "-f", SANDBOX_PROFILE, "-D", f"WORK={os.path.realpath(scratch)}",
            "-D", f"GITDIR={os.path.realpath(os.path.join(scratch, 'clone', '.git'))}",
            "-D", f"HOME={os.path.realpath(os.path.expanduser('~'))}"] + cmd


def run_suites(run, scratch, pr, sha, main_sha):
    """Every suite runs in its own fresh clone and its own scratch folder (the sandbox's WORK), so
    no suite can change the files another suite runs (second checker, #104 round 9). Each clone
    is checked right after its suite: the PR's tests run with this user's rights."""
    found = suites(fresh_clone(run, os.path.join(scratch, "suite-0"), pr, sha, main_sha))
    if not found:
        raise Refused("no test suites found")
    results = {}
    for i, d in enumerate(found):
        work = os.path.join(scratch, f"suite-{i}")
        clone = os.path.join(work, "clone") if i == 0 else fresh_clone(run, work, pr, sha, main_sha)
        digest = git_dir_digest(clone)
        nonce = os.urandom(8).hex()
        cmd = [sys.executable, "-I", RUNNER, f"{d}/tests"]   # nonce via stdin: argv is readable
        r = sh(sandboxed(cmd, work), run, clone,
               timeout=CONFIG["suite_timeout_s"], env=test_env(work), input=nonce + "\n")
        last = (r.stdout or "").strip().splitlines()[-1:] or [""]
        ok = r.returncode == 0 and re.fullmatch(rf"SAFE_MERGE {nonce} ok [1-9]\d*", last[0])
        results[d] = "OK" if ok else f"FAILED (exit {r.returncode})"
        clone_intact(run, clone, sha, digest)
    return results


MAIN = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))   # the trusted checkout


# the second checker, and the content check (with the tools modules it imports) that
# xreview/cited.py loads from this checkout (brief 2026-11-22, simpler design; cited.PINNED)
CHECKER = ["xreview", "tools/common.py", "tools/gitstore.py", "tools/briefings.py",
           "tools/content_check.py"]


def trusted_tools(run, main):
    """The gate and the second checker must be main's own code, never the PR's: the checkout this
    script runs from must have xreview/ and the content check xreview/cited.py loads (CHECKER)
    exactly as origin/main, and this script must
    equal origin/main's copy. The single exception: origin/main has no safe_merge.py yet (the
    merge that brings it in), which is logged as a bootstrap."""
    must(["git", "fetch", "-q", "origin", "main"], run, main, "git fetch (main checkout)")
    if must(["git", "status", "--porcelain", "--"] + CHECKER, run, main, "git status (main)") \
            or sh(["git", "diff", "--quiet", "origin/main", "--"] + CHECKER, run, main).returncode:
        raise Refused("the main checkout's xreview/ or content check is not exactly origin/main")
    # skip-worktree / assume-unchanged would hide edits from status and diff
    if re.search(r"^([a-z]|S) ", must(["git", "ls-files", "-v", "--"] + CHECKER + ["mergegate"],
                                      run, main, "git ls-files (main)"), re.M):
        raise Refused("the main checkout hides changes (skip-worktree or assume-unchanged)")
    must(["git", "rev-parse", "--verify", "-q", "origin/main"], run, main, "origin/main unknown")
    r = sh(["git", "show", "origin/main:mergegate/safe_merge.py"], run, main)
    if r.returncode != 0:
        # bootstrap only if the file has never been on main (one-time), never on any git error
        hist = must(["git", "log", "--format=%H", "origin/main", "--", "mergegate/safe_merge.py"],
                    run, main, "git log (main)")
        if hist or "does not exist" not in (r.stderr or "") and "exists on disk" not in (r.stderr or ""):
            raise Refused("can't read origin/main's safe_merge.py (and it was on main before)")
        return "bootstrap: origin/main has never had safe_merge.py"
    with open(os.path.realpath(__file__), encoding="utf-8") as f:
        if f.read() != (r.stdout or ""):
            raise Refused("this safe_merge.py differs from origin/main's copy")
    # its config and the test sandbox profile too
    if must(["git", "status", "--porcelain", "--", "mergegate"], run, main, "git status (main)") \
            or sh(["git", "diff", "--quiet", "origin/main", "--", "mergegate"], run, main).returncode:
        raise Refused("the main checkout's mergegate/ is not exactly origin/main")
    return "origin/main"


def same_checkout(run, root, sha):
    if must(["git", "status", "--porcelain"], run, root, "git status"):
        raise Refused("checkout has uncommitted or untracked files")
    # the checker runs in this worktree: hidden edits (skip-worktree) would show it other bytes
    if re.search(r"^([a-z]|S) ", must(["git", "ls-files", "-v"], run, root, "git ls-files"), re.M):
        raise Refused("the PR checkout hides changes (skip-worktree or assume-unchanged)")
    if must(["git", "rev-parse", "HEAD"], run, root, "git rev-parse") != sha:
        raise Refused("checkout is not on the PR's head commit")


def claude_review_ok(path, sha):
    """Thorough mode needs a separate Claude review of this exact commit: a text file that names
    the full head sha and has a `VERDICT: pass` or `VERDICT: concerns` line."""
    if not path:
        raise Refused("thorough mode: a separate Claude review is required (--claude-review FILE)")
    try:
        with open(path, encoding="utf-8") as f:
            text = f.read()
    except OSError:
        raise Refused("thorough mode: the Claude review file can't be read") from None
    lines = re.findall(r"^VERDICT:.*$", text, re.M | re.I)
    m = re.fullmatch(r"VERDICT:\s*(pass|concerns|block)\s*", lines[0], re.I) if len(lines) == 1 else None
    if sha not in text or not m or m.group(1).lower() == "block":
        raise Refused("thorough mode: the Claude review must name this commit and pass "
                      "(exactly one 'VERDICT: pass|concerns' line)")
    return {"file": path, "verdict": m.group(1).lower(),
            "sha256": hashlib.sha256(text.encode()).hexdigest()}


def log(entry):
    os.makedirs(os.path.dirname(LOG), exist_ok=True)
    with open(LOG, "a") as f:
        f.write(json.dumps(entry, sort_keys=True) + "\n")


def safe_merge(args, run=subprocess.run, out=print):
    root = os.path.realpath(args.repo)
    entry = {"at": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
             "pr": args.pr, "risk": args.risk, "security": args.security}
    if os.path.realpath(__file__).startswith(root + os.sep):   # the worker never grades itself
        entry["result"] = "REFUSED: run from the PR's own copy"
        log(entry)
        out("MERGE REFUSED: run safe_merge.py from the main checkout, not from the PR's own copy")
        return 1
    scratch = tempfile.mkdtemp(prefix="safe_merge-")
    try:
        if not isinstance(CONFIG, dict) or not all(k in CONFIG for k in (
                "suite_timeout_s", "gate_timeout_s", "claude_review_for", "sandbox",
                "reviewed_head_marker", "thorough_marker", "command_timeout_s", "default_risk")):
            raise Refused("mergegate/config.json missing or incomplete")
        repo = must(["gh", "repo", "view", "--json", "nameWithOwner", "--jq", ".nameWithOwner"],
                    run, MAIN, "gh repo view")
        REPO[0] = repo   # every gh pr call names main's repo, never the PR worktree's remote
        info = pr_info(args.pr, run, root)
        sha = info["headRefOid"]
        entry["sha"] = sha
        # no Risk: line = unsure = the higher level: MEDIUM at least (BUILD-STRATEGY §4)
        declared = declared_risk(info.get("body")) or CONFIG["default_risk"]
        if RISKS.index(declared) > RISKS.index(args.risk):
            raise Refused(f"--risk {args.risk} is lower than the PR's own risk ({declared}; "
                          "no 'Risk:' line counts as MEDIUM)")
        if re.search(r"security\W*relevant", info.get("body") or "", re.I) and not args.security:
            raise Refused("the PR says it is security-relevant: run with --security")
        entry["tools"] = trusted_tools(run, MAIN)
        same_checkout(run, root, sha)
        main_sha = github_main(run, MAIN, repo)
        fetch_pr(run, args.pr)
        results = run_suites(run, scratch, args.pr, sha, main_sha)
        same_checkout(run, root, sha)
        trusted_tools(run, MAIN)
        entry["suites"] = results
        bad = [d for d, v in results.items() if v != "OK"]
        if bad:
            raise Refused(f"test suites failed on {sha[:7]}: {', '.join(bad)}")
        # every risk goes to the checker: it decides day mode (config xreview/config.json "day")
        gate = [sys.executable, os.path.join(MAIN, "xreview", "xreview.py"), "gate",
                "--pr", str(args.pr),
                "--risk", args.risk, "--rework-round", str(args.rework_round)]
        if args.security:
            gate.append("--security")
        if args.important:   # Grok after the critic (the owner, 25 Nov 2026)
            gate.append("--important")
        if getattr(args, "urgent", None):   # the manager's call: Grok by day (urgent.max_per_day)
            gate += ["--urgent", args.urgent]
        if getattr(args, "redesign", False):   # the one redesign's new head (xreview README)
            gate.append("--redesign")
        # evidence for the round judge past a round-limit STOP (spec 2026-11-27 v2): every
        # suite passed on this head (just checked above). The judge reads only --tests-passed-on;
        # the gate accepts --claude-review and does not use it (to drop: wiki/plan.md follow-ups)
        gate += ["--tests-passed-on", sha]
        if args.claude_review:
            gate += ["--claude-review", os.path.abspath(args.claude_review)]
        g = sh(gate, run, root, timeout=CONFIG["gate_timeout_s"])   # > the gate's own wait
        said = (g.stdout or "").strip()
        out(said)
        tiers = re.findall(r"^review tier (\w+)$", g.stderr or "", re.M)
        entry["review_tier"] = tiers[-1] if tiers else None
        if g.returncode != 0:
            entry["xreview_exit"] = g.returncode
            raise Refused(f"second checker did not allow the merge (exit {g.returncode})")
        if len(tiers) != 1:
            raise Refused("the second checker did not say which tier it used")
        if tiers[0] == "none":   # no review at all: only LOW without security (fail closed)
            if args.risk != "LOW" or args.security or args.important:
                raise Refused(f"the second checker ran no review for {args.risk}"
                              + (" with --important" if args.important else ""))
        else:
            if tiers[0] in ("critic", "day") and (args.risk == "HIGH" or args.security
                                                  or args.important):
                raise Refused("the second checker ended with the critic for HIGH, security or "
                              "--important (Grok strict is needed)")
            entry["xreview_exit"] = g.returncode
            if f"{CONFIG['reviewed_head_marker']} {sha}" not in (g.stderr or ""):
                raise Refused("the second checker did not confirm it reviewed this exact commit")
            # thorough mode (the owner, 4 Nov) needs a separate Claude review; HIGH and security always
            # need one too, so nothing depends on the checker's wording
            need = CONFIG["claude_review_for"]
            if args.risk in need or (args.security and "security" in need) or \
                    ("thorough" in need and CONFIG["thorough_marker"] in said):
                entry["claude_review"] = claude_review_ok(args.claude_review, sha)
        if pr_head(args.pr, run, root) != sha:
            raise Refused("PR head moved while checking")
        same_checkout(run, root, sha)
        trusted_tools(run, MAIN)
        if github_main(run, MAIN, repo) != main_sha:   # main may have moved during a long check
            raise Refused("main moved while checking (merge main in, then run again)")
        must(["gh", "pr", "merge", str(args.pr), "--repo", repo, "--merge", "--match-head-commit", sha],
             run, root, "gh pr merge")
    except Refused as e:
        entry["result"] = f"REFUSED: {e}"
        log(entry)
        out(f"MERGE REFUSED: {e}")
        return 1
    finally:
        shutil.rmtree(scratch, ignore_errors=True)   # the script's own temporary clone
    entry["result"] = "MERGED"
    log(entry)
    out(f"MERGED #{args.pr} at {sha[:7]} (all {len(entry['suites'])} suites OK"
        + (", second checker passed" if "xreview_exit" in entry else "") + ")")
    return 0


def main(argv=None, run=subprocess.run):
    p = argparse.ArgumentParser(description="merge a PR only if every test suite passes on its exact head")
    p.add_argument("--pr", type=int, required=True)
    p.add_argument("--risk", choices=["LOW", "MEDIUM", "HIGH"], required=True)
    p.add_argument("--security", action="store_true", help="security-relevant change")
    p.add_argument("--urgent", metavar="REASON", help="the manager's call: Grok for important "
                   "work by day, one fast pass, at most urgent.max_per_day a day (xreview config; "
                   "without it Grok runs only in the night window)")
    p.add_argument("--important", action="store_true", help="on the analyzer's important list "
                   "although no listed path changes (Grok strict after the critic)")
    p.add_argument("--rework-round", type=int, default=0)
    p.add_argument("--redesign", action="store_true", help="this head is the simpler design the "
                   "round judge asked for (once per branch: a fresh round count and budget)")
    p.add_argument("--claude-review", help="thorough mode: file with the separate Claude review "
                   "(names the head sha, has a VERDICT: pass|concerns line)")
    p.add_argument("--repo", required=True, help="the PR's worktree (run this script from the "
                   "main checkout, never the PR's own copy)")
    return safe_merge(p.parse_args(argv), run)


if __name__ == "__main__":
    sys.exit(main())
