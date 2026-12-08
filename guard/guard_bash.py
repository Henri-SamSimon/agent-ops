#!/usr/bin/env python3
"""PreToolUse hook (Bash): the real backstop behind the deny list (xreview review of #104, 5 Nov).

The deny globs in settings.json match plain text, so `gh "pr" "merge"` or `gh $'pr' $'merge'`
slip past them. This hook strips quotes, `$` and backslashes first, then blocks (exit 2, the tool
does not run). It is a backstop against slips, not a boundary: shell expansion (`x=merge; gh pr
$x`), a script, or an existing gh alias still get past it. The real boundary would be branch
protection on main (the owner's decision). Side effect: any command with gh and the word merge is
blocked only in the gh pr merge / gh alias forms; a PR body may say "merge".
  - any command that uses gh and the word merge (raw merges, `gh api .../merge`, aliases),
  - a GitHub API merge call (REST /merge or /merges, GraphQL mergePullRequest, auto-merge),
  - a direct git push to main,
  - safe_merge.py with anything chained or redirected after it,
  - ssh/scp to builder together with sudo, su, doas, pkexec or runuser (on either side),
  - the analyzer's grant step, `xreview.py grant-round` / `grant-store`, anywhere, and over
    ssh/scp to builder any use of the grant records or a write into the analyzer's state
    (~/.local/state/xreview): one more review round is the owner's step only (the owner, 16 Nov 2026,
    "1. yes"; raw/owner/2026-11-16/2026-11-16-guard-grant-round-yes-owner.md). Reading the state
    with plain cat/ls/tail stays allowed.
It also logs every use of the builder login (the owner, 4 Nov: "log every use") into
~/ops/logs/ssh-builder.log, matched on the same normalised text (replaces
log-ssh-builder.sh, which missed `ssh "builder"`).
The gate itself is mergegate/safe_merge.py; its own `gh pr merge` runs as a subprocess, which this
hook never sees. Standard library only; never prints the command.
"""

import codecs
import datetime
import json
import os
import re
import sys

LOG = os.path.expanduser("~/ops/logs/ssh-builder.log")
BUILDER = re.compile(r"\b(ssh|scp)\b[^\n;&|]*\bbuilder\b|(^|\s)builder:")

RULES = [
    # gh [flags] pr [flags] merge, and gh aliases that mention merge (a plain "merge" in a PR
    # body is fine; second checker, #104 round 6)
    (re.compile(r"\bgh(\s+-{1,2}[\w-]+(=\S+|\s+[^-\s]\S*)?)*\s+pr(\s+-{1,2}[\w-]+(=\S+|\s+[^-\s]\S*)?)*\s+merge\b|\bgh\s+alias\b[\s\S]*\bmerge\b"),
     "raw merge: use mergegate/safe_merge.py"),
    (re.compile(r"api\.github\.com[\s\S]*/merges?\b|/pulls/\d+/merge\b|/merges\b"
                r"|mergepullrequest|automerge", re.I), "GitHub API merge"),
    (re.compile(r"git/refs?\b[\s\S]*(-X|--method|-f\b|-F\b|--field|--raw-field|--input|"
                r"x-http-method-override)|(-X|--method)\s+(PATCH|POST|PUT|DELETE)[\s\S]*git/refs?\b"
                r"|\b(update|create|delete)refs?\b", re.I), "no writes to git refs via the API"),
    (re.compile(r"^(?=[\s\S]*\b(ssh|scp)\b)(?=[\s\S]*\bbuilder\b)(?=[\s\S]*(\.ssh\b|\.config/"
                r"(xreview|gh)\b|cursor\.env|\.env\b|id_(rsa|ed25519)|\bcurl\b|\bwget\b))"),
     "ssh builder: no key files, no downloads (home work only)"),
    (re.compile(r"safe_merge\.py[\s\S]*([\n;&|<>`]|\$\()"), "safe_merge.py must run alone"),
    (re.compile(r"^(?=[\s\S]*\b(ssh|scp)\b)(?=[\s\S]*\bbuilder\b)"
                r"(?=[\s\S]*\b(sudo|su|doas|pkexec|runuser)\b)"), "no sudo/su with ssh builder"),
    # The owner, 16 Nov 2026: one more analyzer round only on the owner's own grant
    (re.compile(r"\bxreview\.py\b[^\n;&|]*\bgrant-(round|store)\b"
                r"|^(?=[\s\S]*\b(ssh|scp|rsync|sftp)\b)(?=[\s\S]*\bbuilder\b)[\s\S]*"
                r"\bgrant-(round|store)\b"),
     "grant-round / grant-store are the owner's step only"),
    (re.compile(r"^(?=[\s\S]*\b(ssh|scp|rsync|sftp)\b)(?=[\s\S]*\bbuilder\b)"
                r"(?=[\s\S]*(state/xreview/grants|\bgrants/br-|\bgrants/pr\d|\bgrants/\*|"
                r"\b(cd|pushd)\b[^\n;&|]*\.local/state\b[^\n;&|]*(&&|;)[^\n]*\bgrants\b))"),
     "ssh builder: no access to the grant records (the owner's step only)"),
    (re.compile(r"^(?=[\s\S]*\b(ssh|scp|rsync|sftp)\b)(?=[\s\S]*\bbuilder\b)"
                r"(?=[\s\S]*(\.local/state\b|\bstate/xreview\b))"
                r"(?=[\s\S]*(>[|&]?\s*\S*(\.local/state|\bstate/xreview)\b|\b(cd|pushd)\b[^\n;&|]*(\.local/state|\bstate/xreview)\b|"
                r"\b(tee|mv|cp|rm|rmdir|truncate|touch|ln|"
                r"chmod|chown|mkdir|rsync|sftp|dd|install|unlink|python3?|perl|ruby|node|awk|ed|ex|vi|"
                r"vim|nano)\b|(?<![^\s;&|('\"/`])(shred|gzip|gunzip|bzip2|xz|unzip|patch|tar|split)\b(?![-./])|\bsed\b[\s\S]*\s(-[A-Za-z]*i|--i)|\bsort\b[\s\S]*\s(-[A-Za-z]*o|--o)|\bscp\b))"),
     "ssh builder: no writes to the analyzer's state (read it with cat/ls/tail and the full path)"),
]


def _ansi_c(m):
    try:
        return codecs.decode(m.group(1).encode("latin-1", "backslashreplace"), "unicode_escape")
    except (UnicodeError, ValueError):
        return m.group(1)


def normalise(cmd):
    """Undo shell quoting tricks: decode $'..' escapes (\\x67, \\147, \\n), then drop quotes,
    backslashes and `$` before quotes/words."""
    cmd = re.sub(r"\\\r?\n", "", cmd)   # line continuations, joined as bash does
    cmd = re.sub(r"\$'((?:[^'\\]|\\.)*)'", _ansi_c, cmd)
    return re.sub(r"[\"'\\]|\$(?=['\"\w{])", "", cmd)


def log_builder(cmd):
    if BUILDER.search(normalise(cmd)) or BUILDER.search(cmd):
        try:
            os.makedirs(os.path.dirname(LOG), exist_ok=True)
            with open(LOG, "a", encoding="utf-8") as f:
                f.write(datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
                        + "  " + cmd.replace("\n", " ")[:300] + "\n")
        except OSError:
            pass   # logging never blocks


def bad_push(flat):
    """A git push is allowed only as `git push [flags] <remote> <branch>` with a branch that is not
    main or HEAD: a bare `git push` from a checkout on main would update main (round 7)."""
    for seg in re.split(r"[;&|\n]+|\$\(|`", flat):
        words = seg.split()
        if "git" not in words or "push" not in words[words.index("git"):]:
            continue
        rest = [w for w in words[words.index("push", words.index("git")) + 1:] if not w.startswith("-")]
        # only plain branch names: no refspec (a:b), no @/HEAD, no refs/..., no main
        if len(rest) < 2 or not all(re.fullmatch(r"[A-Za-z0-9._-][A-Za-z0-9._/-]*", w)
                                    and w not in ("main", "HEAD") and not w.startswith("refs/")
                                    and not w.endswith("/main") for w in rest[1:]):
            return True
        if any(w in ("--all", "--mirror") for w in words):
            return True
    return False


def check(cmd):
    """The reason to block, or None."""
    raw, flat = cmd, normalise(cmd)
    for rx, why in RULES:
        if rx.search(flat) or rx.search(raw):
            return why
    if bad_push(flat):
        return "git push only as: git push <remote> <branch> (never main)"
    return None


def main():
    try:
        cmd = (json.load(sys.stdin).get("tool_input") or {}).get("command") or ""
    except (ValueError, AttributeError):
        print("blocked by guard_bash.py: unreadable hook input", file=sys.stderr)
        return 2   # fail closed
    try:
        log_builder(cmd)
        why = check(cmd)
    except Exception:   # a crash must not let the command through (exit 2 = block)
        print("blocked by guard_bash.py: internal error", file=sys.stderr)
        return 2
    if why:
        print(f"blocked by guard_bash.py: {why}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
