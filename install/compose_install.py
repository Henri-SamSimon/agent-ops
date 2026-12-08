#!/usr/bin/env python3
"""Install a compose project on the server from a merged commit, with a way back.

A manager session runs this on the Mac (the owner, 3 Dec 2026: "yes build it";
raw/owner/2026-12-03/2026-12-03-results-only-owner.md). Steps, all over `ssh server` as the deploy user:

  1. the commit is on origin/main of the project's repo (checked on the Mac);
  2. the server's copy equals the installed version (VERSION file, or --baseline): no hand
     changes get overwritten;
  3. the new files go into a staging folder next to the project; the pre-switch checks run;
  4. backup: a copy of the installed files (never the whole folder, which holds a login file),
     with a timestamp; the override file in it names the image tag that runs now;
  5. install: copy the files, write VERSION and the override file with this run's own image
     tag, `docker compose build`, `docker compose up -d`;
  6. live check; if it fails: roll back from the backup, then check again;
  7. a deploy log on the Mac (the manager files it into raw/system/).

Walls: only the two projects in PROJECTS (hard-coded; the config holds their checks, it cannot add
a project); only plain file names inside the project's folder; no
`down -v`, no `--volumes`, no volume or system prune, no rm, no sudo, no secret files. Command
output never goes into the log (container output is untrusted and can hold token-like text).

Images: no image name is ever moved. Each run builds its own tag (`<image>:<commit>-<run id>`),
named in `docker-compose.override.yml`, which compose loads by itself. The way back is the old
override file (or none, on a first install): there is no `docker tag` and no image check.

Exit codes: 0 installed, 2 refused (nothing changed on the server's live project), 4 rolled back,
5 rollback failed or not allowed (the manager must look), 1 anything else.
Standard library only.
"""

import argparse
import datetime
import hashlib
import json
import os
import re
import shlex
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
CONFIG = os.path.join(HERE, "projects.json")
SSH = ["ssh", "-o", "BatchMode=yes", "-a", "-x", "server"]     # the deploy user; never root
LOG_DIR = os.path.expanduser("~/ops/logs/compose-install")
# The compose projects the owner lifted "Docker is the owner's step" for (3 Dec 2026). Another name here
# is a loosening of a wall: it needs the owner's yes.
PROJECTS = ("mailbox-worker", "tts-app")
LOCAL_S = 1800                  # the local limit of one ssh call
# per project, from its projects.json entry: backup folders kept, and the server-side limits of
# build and up (both must stay under LOCAL_S, so the command stops there before this side gives up)
TUNABLES = {"keep_backups": 3, "build_s": 1500, "up_s": 600}

NAME = re.compile(r"[a-z0-9][a-z0-9-]*")
FILE = re.compile(r"[A-Za-z0-9_][A-Za-z0-9._-]*(/[A-Za-z0-9_][A-Za-z0-9._-]*)*")
IMAGE = re.compile(r"[a-z0-9][a-z0-9._/-]*")        # the base name; the tag is this run's own
OVERRIDE = "docker-compose.override.yml"            # compose loads it by itself; the script writes it
HEADER = "# written by compose_install.py: the image tag of the installed version"  # its first line
SHA = re.compile(r"[0-9a-f]{40}")
SECRET_FILE = re.compile(r"(\.env$|\.env\.(?!example$)|credentials|\.pem$|\.key$|(^|/)id_(rsa|ed25519))")
WALLS = [
    (re.compile(r"\bdown\b[^\n;&|]*\s(-[A-Za-z]*v[A-Za-z]*|--volumes)(\s|$)"), "down -v"),
    (re.compile(r"--volumes\b"), "--volumes"),
    (re.compile(r"\bvolume\s+(rm|remove|prune)\b"), "docker volume rm/prune"),
    (re.compile(r"\bsystem\s+prune\b"), "docker system prune"),
    (re.compile(r"(?<![\w-])rm\s"), "rm"),
    (re.compile(r"\b(sudo|su|doas|pkexec)\b"), "sudo"),
    (re.compile(r"\.env\b(?!\.example)|\.git-credentials|\.ssh/"), "a secret file"),
]


class Refused(Exception):
    """Stop before the live project changes."""


def wall(cmd):
    """Refuse a remote command that touches a wall. Every command passes here before ssh."""
    for rx, what in WALLS:
        if rx.search(cmd):
            raise Refused(f"wall: {what} is never run")
    return cmd


def origin_of(url):
    """`owner/repo` of a git URL (https, ssh or a path), or None."""
    m = re.search(r"[:/]([^/:\s]+/[^/\s]+?)(\.git)?/?\s*$", url)
    return m.group(1) if m else None


# The fixed form of a docker call in a config check: the project's own name comes right after
# the verb, with no flag before it (docker's flag grammar is not parsed: `-iu x` hid a second
# name). After the name, exec takes its command; the others take only these `--flag=value` words,
# and their whole segment is made of the PLAIN characters only: the remote shell expands `$`, so
# `--format=x${IFS}other-app` would be a second name. The one redirection is the exact word `2>&1`.
LONG_FLAGS = {
    "logs": r"--(since|tail)=[\w.:-]+",
    "inspect": r"--format=.+",
}
PLAIN = re.compile(r"""[A-Za-z0-9 _.:{}'"=,/-]*""")


def fixed_form(verb, text, name):
    if verb == "exec":
        return text.split()[:1] == [name]
    if not PLAIN.fullmatch(text):
        return False
    try:
        words = shlex.split(text)
    except ValueError:
        return False
    return words[:1] == [name] and all(re.fullmatch(LONG_FLAGS[verb], w) for w in words[1:])


CHECK_VERBS = re.compile(r"(exec|logs|inspect|ps|compose (ps|logs|run --rm --no-deps))\s")


def check_ok(c, name):
    """A config check: the keys exist, the patterns compile, the command passes the walls, and
    every docker call in it is a known verb on this project's own container or folder."""
    if not isinstance(c.get("name"), str) or not isinstance(c.get("cmd"), str):
        raise Refused("a check in the config needs a name and a cmd")
    for rx in c.get("expect", []) + c.get("forbid", []):
        try:
            re.compile(rx)
        except re.error as e:
            raise Refused(f"check {c['name']!r}: bad pattern ({e})") from None
    wall(c["cmd"])
    if any(t in c["cmd"] for t in ("$(", "`", "<(", ">(")):   # a second command hidden inside
        raise Refused(f"check {c['name']!r}: no command or process substitution ($(...), a "
                      "backtick, <(...), >(...))")
    in_folder = False
    for seg in re.split(r"[;&|\n]+", re.sub(r"\s2>&1(?=\s|$)", " ", c["cmd"])):
        seg = seg.strip(" {}")
        if seg.startswith("cd "):
            in_folder = seg.split()[1:] == [f"~/{name}"]
            continue
        if "docker" not in seg.lower():
            continue
        m = re.match(r"docker\s+(.*)", seg)
        rest = m.group(1) + " " if m else ""
        compose = rest.startswith("compose ")
        named = re.search(rf"(?<![\w./-]){re.escape(name)}(?![\w.-])", rest)
        target = re.match(r"(exec|logs|inspect)\s+(.*)", rest)
        if (not CHECK_VERBS.match(rest) or not (named or (compose and in_folder))
                or (target and not fixed_form(target.group(1), target.group(2), name))
                or re.search(r"\s(-v|--volume|--mount|--privileged)\b", rest)
                or (compose and re.search(r"\s(-f|-p|--file|--project\S*)\b", rest))):
            raise Refused(f"check {c['name']!r}: a docker call must be a read or exec on "
                          f"{name} itself")


def load_project(name, path=None):
    if name not in PROJECTS or not NAME.fullmatch(name):
        raise Refused(f"project {name!r} is not one of {', '.join(PROJECTS)} (another project "
                      "needs the owner's yes)")
    with open(path or CONFIG, encoding="utf-8") as f:
        projects = json.load(f)["projects"]
    if name not in projects:
        raise Refused(f"project {name!r} has no entry in projects.json yet")
    p = projects[name]
    if not IMAGE.fullmatch(p["image"]) or not NAME.fullmatch(p["service"]):
        raise Refused("image (a base name, no tag) or service in the config is not a plain name")
    if not p["files"] or OVERRIDE in p["files"]:
        raise Refused(f"files in the config: at least one, and never {OVERRIDE} (the script writes it)")
    for key, default in TUNABLES.items():
        v = p.setdefault(key, default)
        if type(v) is not int or v < 1 or (key != "keep_backups" and v >= LOCAL_S):
            raise Refused(f"{key} in the config: a whole number from 1"
                          + ("" if key == "keep_backups" else f", under {LOCAL_S}"))
    for f in p["files"]:
        if not FILE.fullmatch(f) or ".." in f.split("/"):
            raise Refused(f"file {f!r}: only plain paths inside the project's folder")
        if SECRET_FILE.search(f):
            raise Refused(f"file {f!r}: a secret file is never installed")
    for group in ("pre_checks", "rollback_guard", "rollback_checks", "no_recreate_checks"):
        for c in p.get(group, []):
            check_ok(c, name)
    for c in p["live"]["checks"]:
        check_ok(c, name)
    return p


def run_local(argv, stdin=None, timeout=LOCAL_S):
    """(exit code, stdout+stderr as text). The one place that starts a process."""
    r = subprocess.run(argv, input=stdin, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                       timeout=timeout)
    return r.returncode, r.stdout.decode("utf-8", "replace")


class Install:
    def __init__(self, name, commit, baseline=None, dry=False, run=None, sleep=None,
                 config=None, now=None):
        self.name, self.commit, self.baseline, self.dry = name, commit, baseline, dry
        self._run, self._sleep = run or run_local, sleep or time.sleep
        self.p = load_project(name, config)
        if not SHA.fullmatch(commit) or (baseline and not SHA.fullmatch(baseline)):
            raise Refused("the commit must be a full 40-character id")
        now = now or datetime.datetime.now(datetime.timezone.utc)
        self.ts = now.strftime("%Y%m%d-%H%M%S")
        self.day = now.strftime("%Y-%m-%d")
        self.dir = f"~/{name}"
        self.baks = f"~/{name}.backups"
        self.bak = f"{self.baks}/{self.ts}"
        self.lock = f"~/{name}.install-lock"
        self.trash = f"~/_to_delete/{self.day}-compose-install"
        self.new = f"~/{name}.new-{self.ts}"
        self.tag = f"{self.p['image']}:{commit[:12]}-{self.ts}"     # this run's own: never written twice
        self.repo = os.path.expanduser(self.p["repo"])
        self.keep_lock = False
        self.staged = False
        self.up_started = False      # False = the running container is still the old one
        # what a backup holds and a rollback restores; the override file names the image tag
        self.kept = [*self.p["files"], OVERRIDE, "VERSION"]
        self.lines = []          # the deploy log
        self.result = "not finished"

    # ---- plumbing
    def note(self, text):
        self.lines.append(text)
        print(text)

    def git(self, *args, binary=False):
        argv = ["git", "-C", self.repo, *args]
        if self.dry:
            self.note(f"DRY  mac: {' '.join(argv)}")
            return 0, b"" if binary else ""
        if binary:      # file content: bytes, never logged
            r = subprocess.run(argv, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
            return r.returncode, r.stdout
        return run_local(argv, timeout=300)

    def ssh(self, cmd, stdin=None, what=None):
        """Run one command on the server. Returns (exit code, output); the output is not logged."""
        wall(cmd)
        if self.dry:
            self.note(f"DRY  ssh server: {cmd}")
            return 0, ""
        rc, out = self._run(SSH + [cmd], stdin)
        self.note(f"- `{what or cmd}` → exit {rc}")
        return rc, out

    def must(self, cmd, stdin=None, what=None):
        rc, out = self.ssh(cmd, stdin, what)
        if rc != 0:
            raise RuntimeError(f"step failed (exit {rc}): {what or cmd}")
        return out

    def check(self, c):
        """One config check: exit 0, every `expect` pattern found, no `forbid` pattern found."""
        rc, out = self.ssh(c["cmd"], what=f"check {c['name']}")
        if self.dry:
            return True
        why = None
        if rc != 0:
            why = f"exit {rc}"
        for rx in c.get("expect", []):
            if not why and not re.search(rx, out, re.I | re.M):
                why = f"expected text missing: /{rx}/"
        for rx in c.get("forbid", []):
            if not why and re.search(rx, out, re.I | re.M):
                why = f"forbidden text found: /{rx}/"
        self.note(f"  - {c['name']}: {'ok' if not why else 'FAILED (' + why + ')'}")
        return not why

    def checks(self, group, tries=1, wait_s=0):
        """All checks of a group pass in one try. An empty group fails (no verifier = FAILED)."""
        if not group:
            self.note("  - no checks in the config: FAILED")
            return False
        for n in range(tries):
            if wait_s and not self.dry:
                self._sleep(wait_s)
            if all(self.check(c) for c in group):       # the first failed check stops the group
                return True
            self.note(f"  try {n + 1}/{tries} failed")
        return False

    # ---- steps
    def check_commit(self):
        self.note("## 1. The commit is on origin/main")
        rc, url = self.git("remote", "get-url", "origin")
        if not self.dry and (rc != 0 or origin_of(url) != self.p["origin"]):
            raise Refused(f"{self.repo} is not a checkout of {self.p['origin']}")
        rc, _ = self.git("fetch", "--quiet", "origin", "main")
        if rc != 0:
            raise Refused("git fetch origin main failed")
        rc, _ = self.git("merge-base", "--is-ancestor", self.commit, "origin/main")
        if rc != 0:
            raise Refused(f"commit {self.commit[:12]} is not on origin/main of {self.p['origin']}")
        if not self.dry:
            self.note(f"- {self.commit} is on origin/main of {self.p['origin']}")

    def files_at(self, commit):
        """{file: (sha256 or None when absent, bytes, mode)} at a commit."""
        out = {}
        for f in self.p["files"]:
            rc, tree = self.git("ls-tree", commit, "--", f)
            if self.dry or rc != 0 or not tree.strip():
                out[f] = (None, b"", "644")
                continue
            rc, data = self.git("show", f"{commit}:{f}", binary=True)
            if rc != 0:
                raise Refused(f"cannot read {f} at {commit[:12]}")
            out[f] = (hashlib.sha256(data).hexdigest(), data,
                      "755" if tree.split()[0] == "100755" else "644")
        return out

    def remote_hashes(self, folder):
        names = " ".join(self.p["files"])
        out = self.must(f'cd {folder} && for f in {names}; do if [ -e "$f" ]; then sha256sum -- '
                        f'"$f"; else echo "MISSING  $f"; fi; done', what=f"hash the files in {folder}")
        got = {}
        for line in out.splitlines():
            parts = line.split(None, 1)
            if len(parts) == 2:
                got[parts[1].strip()] = None if parts[0] == "MISSING" else parts[0]
        return got

    def check_drift(self):
        self.note("## 2. The server copy equals the installed version")
        rc, out = self.ssh(f"cat {self.dir}/VERSION 2>/dev/null; true", what="read VERSION")
        installed = out.strip() if SHA.fullmatch(out.strip()) else self.baseline
        o = f"{self.dir}/{OVERRIDE}"        # not in git: the script replaces only a file it wrote
        first = self.must(f"if [ -e {o} ] || [ -L {o} ]; then head -n 1 {o}; echo; fi",
                          what="read the first line of the override file")
        if first and first.split("\n")[0] != HEADER:
            raise Refused(f"a hand-made {OVERRIDE} exists on the server: "
                          "move it into the repo or away first")
        if self.dry:
            self.note("DRY  compare the server's file hashes with the installed commit (VERSION or --baseline)")
            return
        if not installed:
            raise Refused("no VERSION file on the server: name the installed commit with --baseline")
        rc, _ = self.git("cat-file", "-e", f"{installed}^{{commit}}")
        if rc != 0:
            raise Refused(f"installed commit {installed[:12]} is not in {self.repo}")
        want = {f: v[0] for f, v in self.files_at(installed).items()}
        got = self.remote_hashes(self.dir)
        drift = sorted(f for f in self.p["files"] if got.get(f, "?") != want[f])
        if drift:
            raise Refused(f"the server copy differs from {installed[:12]} in: {', '.join(drift)} "
                          "(a hand change on the server; put it into the repo first)")
        self.note(f"- no drift against {installed}")

    def stage(self):
        self.note("## 3. Stage the new files, pre-switch checks")
        new = self.files_at(self.commit)
        missing = [f for f, v in new.items() if v[0] is None]
        if missing and not self.dry:
            raise Refused(f"not in the commit: {', '.join(missing)}")
        self.staged = True
        self.must(f"mkdir {self.new}")
        for f, (_, data, mode) in new.items():
            if "/" in f:
                self.must(f"mkdir -p {self.new}/{os.path.dirname(f)}")
            self.must(f"cat > {self.new}/{f} && chmod {mode} {self.new}/{f}", stdin=data)
        if not self.dry:
            got = self.remote_hashes(self.new)
            if any(got.get(f) != v[0] for f, v in new.items()):
                raise Refused("a staged file differs from the commit (transfer error)")
        if self.p.get("pre_checks") and not self.checks(self.p["pre_checks"]):
            raise Refused("a pre-switch check failed; nothing was switched")

    def backup(self):
        self.note("## 4. Backup")
        # only the files this script installs, plus VERSION: never the whole folder, which
        # holds a login file (secret files are a wall: never copied)
        self.must(f"mkdir -p {self.bak}")
        for f in self.kept:
            if "/" in f:
                self.must(f"mkdir -p {self.bak}/{os.path.dirname(f)}")
            self.must(f"if [ -e {self.dir}/{f} ]; then cp -p {self.dir}/{f} {self.bak}/{f}; fi")
        self.must(f"test -d {self.bak}", what="the backup exists")
        self.note(f"- way back: folder `{self.bak}` (its override file, or none, names the image before)")

    def install(self):
        self.note("## 5. Install")
        for f in self.p["files"]:
            if "/" in f:
                self.must(f"mkdir -p {self.dir}/{os.path.dirname(f)}")
            self.must(f"cp -p {self.new}/{f} {self.dir}/{f}")
        self.must(f"cat > {self.dir}/VERSION", stdin=(self.commit + "\n").encode())
        self.must(f"cat > {self.dir}/{OVERRIDE}", stdin=(
            f"{HEADER}\n"
            f"services:\n  {self.p['service']}:\n    image: {self.tag}\n").encode())
        got = self.must(f"cd {self.dir} && docker compose config --images",
                        what="the image tag that compose will build and run")
        if not self.dry and self.tag not in got.split():
            raise RuntimeError("compose does not use this run's image tag; nothing was built")
        # `timeout` on the server is shorter than the local ssh timeout: the command stops there
        # before this side gives up, so a rollback never starts under a running build
        self.must(f"cd {self.dir} && timeout {self.p['build_s']} docker compose build")
        self.up_started = True
        self.must(f"cd {self.dir} && timeout {self.p['up_s']} docker compose up -d --force-recreate")

    def live_check(self):
        self.note("## 6. Live check")
        live = self.p["live"]
        return self.checks(live["checks"], live.get("tries", 1), live.get("wait_s", 0))

    def rollback(self):
        """Back to the backup. True only when the old version runs again and its checks pass.
        A failed step or a timeout anywhere in here is a failed rollback, never a crash.
        The restored override file names the old image tag (none on a first install: the new
        one moves away). When `up -d` never started, the old container still runs: only the
        files go back; no guard and no recreate (a recreate can stop a task in flight)."""
        self.note("## Roll back")
        recreate = self.up_started
        try:
            if not recreate:
                self.note("- `up -d` did not start: the old container still runs; no recreate")
            elif self.p.get("rollback_guard") and not self.checks(self.p["rollback_guard"]):
                self.note("- the rollback guard failed: NO rollback (the old version must not start now)")
                return False
            for f in self.kept:      # a file the backup does not have was new: move it away
                self.must(f"if [ -e {self.bak}/{f} ]; then cp -p {self.bak}/{f} {self.dir}/{f}; "
                          f"elif [ -e {self.dir}/{f} ]; then mv {self.dir}/{f} "
                          f"{self.new}/{f.replace('/', '_')}.rolled-back; fi")
            if recreate:
                self.must(f"cd {self.dir} && timeout {self.p['up_s']} docker compose up -d --no-build "
                          "--force-recreate --remove-orphans")
            self.note("## Check again after the rollback")
            live = self.p["live"]
            group = self.p.get("rollback_checks")
            if not recreate:        # the old container was never replaced: its restart count is
                group = self.p.get("no_recreate_checks", group)     # its whole life, not this run
            return self.checks(group, live.get("tries", 1), live.get("wait_s", 0))
        except Exception as e:      # whatever it is: a failed rollback, never a crash
            self.note(f"- {type(e).__name__}: {e}")
            return False

    def server_idle(self):
        """After a local ssh timeout: does a compose command still run on the server? Look before
        any rollback (no blind second command). Unreachable counts as not idle."""
        try:
            rc, out = self.ssh("pgrep -f '[d]ocker compose (build|up|run)' >/dev/null && echo BUSY || echo IDLE",
                               what="is a compose command still running?")
            return rc == 0 and out.strip() == "IDLE"
        except Exception:
            return False

    def tidy(self):
        """After a good install: staging folder and old backups move away (never a delete)."""
        self.note("## 7. Tidy (a move, never a delete)")
        try:
            self.drop_staging()
            self.ssh(f"cd {self.baks} && ls -1d 20* | sort -r | tail -n +{self.p['keep_backups'] + 1} | "
                     'while read d; do mkdir -p _to_delete && mv "$d" _to_delete/; done',
                     what=f"keep the newest {self.p['keep_backups']} backup folders, move older ones to "
                          f"{self.baks}/_to_delete/")
        except subprocess.TimeoutExpired as e:
            self.note(f"- tidy did not finish: {e}")

    def drop_staging(self):
        """A refused run leaves no staging folder behind (a move, never a delete)."""
        if not self.staged:
            return
        try:
            self.ssh(f"mkdir -p {self.trash} && mv {self.new} {self.trash}/")
        except Exception as e:
            self.note(f"- the staging folder `{self.new}` stays: {type(e).__name__}")

    def take_lock(self):
        rc, _ = self.ssh(f"mkdir {self.lock}", what="take the install lock")
        if rc != 0:
            raise Refused(f"another install of {self.name} runs, or a crashed run left `{self.lock}` "
                          "(look, then move that folder away)")

    def release_lock(self):
        if self.keep_lock:
            self.note(f"- the install lock `{self.lock}` stays (see the result)")
            return
        try:
            self.ssh(f"mkdir -p {self.trash} && mv {self.lock} {self.trash}/lock-{self.ts}",
                     what="release the install lock")
        except subprocess.TimeoutExpired as e:
            self.note(f"- the lock `{self.lock}` was not released: {e}")

    def go(self):
        """Run the install. Returns the exit code."""
        self.note(f"# Deploy log: compose install of `{self.name}` ({self.day})")
        self.note(f"Commit: `{self.commit}` · run id: `{self.ts}` · server: `ssh server` (the deploy user)"
                  + (" · DRY RUN, nothing runs" if self.dry else ""))
        try:
            self.check_commit()
            self.take_lock()
        except (Refused, RuntimeError, subprocess.TimeoutExpired) as e:
            self.result = f"REFUSED: {e}. The live project did not change."
            return 2
        try:
            return self.locked()
        finally:
            self.release_lock()

    def locked(self):
        changed, why = False, "the live check failed"
        try:
            self.check_drift()
            self.stage()
            self.backup()
            changed = True
            # from here the lock stays unless a return below releases it on purpose: an interrupt
            # (Ctrl-C, not an Exception) skips the rollback, and the files then name this run
            self.keep_lock = True
            self.install()
            ok = self.live_check()
        except Exception as e:      # after the backup, any error at all means: roll back
            if not changed:
                if not isinstance(e, (Refused, RuntimeError, subprocess.TimeoutExpired)):
                    self.drop_staging()
                    raise
                self.result = f"REFUSED: {e}. The live project did not change."
                self.drop_staging()
                return 2
            why = f"{type(e).__name__}: {e}"
            self.note(f"- {why}")
            ok = False
            if isinstance(e, subprocess.TimeoutExpired) and not self.server_idle():
                self.keep_lock = True       # no second run under a compose command that still runs
                self.result = ("NO ROLLBACK: ssh timed out and a compose command still runs on the "
                               "server (or the server does not answer). The manager must look now. "
                               f"The install lock `{self.lock}` stays: move it away after the look. "
                               f"Backup: folder `{self.bak}`.")
                return 5
        if self.dry:
            self.keep_lock = False
            self.tidy()
            self.note("\nOnly when the live check or an install step fails:")
            self.rollback()
            self.result = "DRY RUN: nothing ran. File modes (chmod) come from git in a real run."
            return 0
        if ok:
            self.keep_lock = False          # installed and checked: the next run may start
            self.tidy()
            self.result = (f"INSTALLED {self.commit[:12]} as image `{self.tag}`; live check ok. "
                           f"Way back: folder `{self.bak}`.")
            return 0
        if self.rollback():
            self.keep_lock = False          # the version before runs again (checked)
            self.result = (f"ROLLED BACK ({why}): the version before runs again (checked). "
                           f"Staged files stay in `{self.new}`.")
            return 4
        # every exit 5 keeps the lock: VERSION and the override file can still name this run's
        # tag, which never passed a live check; a next run would take them as the way back
        self.keep_lock = True
        self.result = (f"ROLLBACK FAILED OR NOT ALLOWED (after: {why}): the manager must look now. "
                       f"Backup: folder `{self.bak}`. The install lock `{self.lock}` stays: check the "
                       "server (files, VERSION, the override file, the container), then move it away.")
        return 5

    def write_log(self, log_dir):
        os.makedirs(log_dir, exist_ok=True)
        path = os.path.join(log_dir, f"{self.day}-compose-install-{self.name}-{self.ts}.md")
        with open(path, "w", encoding="utf-8") as f:
            f.write("\n".join(self.lines) + "\n")
        return path


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--project", required=True)
    ap.add_argument("--commit", required=True, help="full commit id, already on origin/main")
    ap.add_argument("--baseline", help="the installed commit, only while the server has no VERSION file")
    ap.add_argument("--dry-run", action="store_true", help="print every step, run nothing")
    ap.add_argument("--log-dir", default=LOG_DIR)
    a = ap.parse_args(argv)
    try:
        job = Install(a.project, a.commit, a.baseline, a.dry_run)
    except (Refused, KeyError, ValueError, OSError) as e:
        print(f"REFUSED: {e}", file=sys.stderr)
        return 2
    code = 1
    try:
        code = job.go()
    finally:                 # the log exists on every exit, a crash included
        job.note(f"\n**Result:** {job.result}")
        if not a.dry_run:
            print("deploy log:", job.write_log(a.log_dir))
    return code


if __name__ == "__main__":
    sys.exit(main())
