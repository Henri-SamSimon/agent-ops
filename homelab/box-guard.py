#!/usr/bin/env python3
"""box-guard: PreToolUse hook for remote workers (root-owned copy: /usr/local/lib/box-guard/
box-guard.py; loaded only from the root-owned managed settings, with allowManagedHooksOnly).
Design: README.md in this folder.

What it is: a seat belt against MISTAKES (a worker that drifts off its brief). Exit 2 = the tool
does not run. What it is NOT: a wall against a hostile worker. `Bash(python3:*)` is a full shell,
and a hook sees only the tool call, not what a script does inside. The walls stay: no GitHub
token or other secret on the worker box, no Windows interop, root only through the door, and the
critic plus the merge gate on the Mac for every PR.

Blocks:
  Bash: root (sudo, su, doas, pkexec, runuser); network tools (ssh, scp, sftp, rsync, curl, wget,
        nc, ncat, socat, telnet, ftp); git push, git remote add/set-url, git clone/fetch/pull of
        a URL, git config, git -c, git submodule; any gh command; nested shells and eval
        (bash, sh, dash, zsh, ksh, busybox, eval in command position; run scripts as ./x.sh); reading the token or other env (printenv, env,
        /proc/*/environ, ~/.claude/settings*.json, ~/.claude.json); persistence (crontab,
        systemctl, nohup, disown, setsid); writes into shell start files (.bashrc, .profile,
        .bash_profile, .zshrc) or ~/.local/bin.
  Read/Write/Edit/NotebookEdit/Glob/Grep: the token files, ~/.claude and /proc; Write/Edit
        outside the worker's folder (the hook input's cwd).
Unreadable input or an internal error = block (fail closed). A missing script file also blocks:
python3 exits 2 when it cannot open the file. Standard library only; never prints the command.
"""

import codecs
import json
import os
import re
import sys

SECRET = (r"(~|\$HOME|/home/[^/\s]+)/\.claude(/|\b)|\.claude/settings[\w.]*\.json|\.claude\.json\b|/proc/[^\s/]+/environ|"
          r"\.config/(gh|git/credentials)|\.ssh/|\.git-credentials")
# git global options before the subcommand: -C dir, --work-tree=x, -C "a b" (the raw command
# keeps the quotes; the normalised one has none)
# command position: start, after ; & | ( ` newline or $( , after env assignments and a few
# wrappers (env, command, exec, nice, time, xargs); so words inside a commit message never match
CMD = r"(^|[;&|(`\n]|\$\()\s*((\w+=\S*|env|command|exec|nice|time|xargs(\s+-\S+)*)\s+)*(\S*/)?"
GOPT = r"""(\s+-[A-Za-z-]+(=\S*)?(\s+("[^"]*"|'[^']*'|[^-\s'"]\S*))?)*"""
RULES = [
    # command words in command position only (CMD), so words in a commit message or a grep pass
    (re.compile(CMD + r"(sudo|su|doas|pkexec|runuser)(\s|$)"), "no root"),
    (re.compile(CMD + r"(ssh|scp|sftp|rsync|curl|wget|nc|ncat|socat|telnet|ftp)(\s|$)"),
     "no network tools"),
    (re.compile(CMD + r"(printenv|env)(\s|$)"), "no token or env reads"),
    # also blocks `bash test.sh`: a worker runs a repo's shell scripts as ./x.sh
    (re.compile(CMD + r"(bash|sh|dash|zsh|ksh|busybox|eval)(\s|$)"), "no nested shells (bash -c hides the command)"),
    # the git SUBCOMMAND only (after global options such as -C dir), not words in a commit message
    (re.compile(CMD + r"git" + GOPT + r"\s+(push|submodule|config|-c)\b"
                r"|" + CMD + r"git" + GOPT + r"\s+remote\s+(add|set-url)\b"
                r"|" + CMD + r"git" + GOPT + r"\s+(clone|fetch|pull)\b[^\n;&|]*(://|@|\s/|\s~)"),
     "git: no push, remotes, config, submodules or fetch from elsewhere"),
    # gh in command position only (start, after ; & | ( ` or $( ), so "grep gh notes.md" still runs
    (re.compile(CMD + r"gh(\s|$)"), "no gh (the manager opens PRs from the Mac)"),
    (re.compile(SECRET), "no token or env reads"),
    (re.compile(CMD + r"(crontab|systemctl|nohup|disown|setsid)(\s|$)"),
     "no background or persistent jobs"),
    # a start-file name as a whole word (after / ~ = { , ` ( or a space; not followed by a
    # letter, digit or -), so user.profile.py passes; .local/bin under any home spelling
    (re.compile(r"(^|[/\s~={,`(])\.(bashrc|profile|bash_profile|bash_login|zshrc)(?![\w-])"
                r"|(~[\w-]*|\$?\{?HOME\}?|/home/[^/\s]+)/\.local/bin\b"),
     "no shell start files or ~/.local/bin"),
]
PATH_SECRET = re.compile(r"(^|/)\.claude/settings[\w.]*\.json$|(^|/)\.claude\.json$|^/proc/|"
                         r"(^|/)\.ssh/|(^|/)\.git-credentials$|(^|/)\.config/gh/")
WRITE_TOOLS = {"Write", "Edit", "MultiEdit", "NotebookEdit"}


def _ansi_c(m):
    try:
        return codecs.decode(m.group(1).encode("latin-1", "backslashreplace"), "unicode_escape")
    except (UnicodeError, ValueError):
        return m.group(1)


def normalise(cmd):
    """Undo simple quoting tricks (same idea as the Mac guard)."""
    cmd = re.sub(r"\\\r?\n", "", cmd)
    cmd = re.sub(r"\$'((?:[^'\\]|\\.)*)'", _ansi_c, cmd)
    return re.sub(r"[\"'\\]|\$(?=['\"\w{])", "", cmd)


QSPAN = re.compile(r"\$?'[^']*'|\"(?:\\.|[^\"\\])*\"")


def _mask_one(m):
    span = m.group(0)
    # bash runs $( ) and backticks inside double quotes: such a span stays visible
    if span.startswith('"') and ("$(" in span or "`" in span):
        return span
    return "Q" if re.search(r"[\s;&|()`<>]", span) else span


def mask(cmd):
    """A quoted span with a space or a separator is a string (a message, a grep pattern), not
    a command: it becomes Q, except a double-quoted span with $( or a backtick (it runs code).
    Quotes inside one word (s"u"do) stay for normalise to undo."""
    return QSPAN.sub(_mask_one, cmd)


def check_bash(cmd):
    flat = normalise(cmd)
    cmdpos = normalise(mask(cmd))
    for rx, why in RULES:
        texts = (cmdpos,) if rx.pattern.startswith(CMD) else (flat, cmd)
        if any(rx.search(t) for t in texts):
            return why
    return None


def check_path(tool, path, cwd):
    if not path:
        return None
    full = os.path.realpath(os.path.join(cwd or "/nonexistent", os.path.expanduser(path)))
    if PATH_SECRET.search(full) or PATH_SECRET.search(path):
        return "no token, key or /proc files"
    home_claude = os.path.realpath(os.path.expanduser("~/.claude"))
    if full == home_claude or full.startswith(home_claude + os.sep):
        return "no reads or writes in ~/.claude (the token lives there)"
    if tool in WRITE_TOOLS:
        root = os.path.realpath(cwd) if cwd else ""
        if not root or not (full == root or full.startswith(root + os.sep)):
            return "writes only inside the worker's folder"
    return None


def check(data):
    tool = data.get("tool_name") or ""
    inp = data.get("tool_input") or {}
    if tool == "Bash":
        return check_bash(inp.get("command") or "")
    path = inp.get("file_path") or inp.get("notebook_path") or inp.get("path") or ""
    why = check_path(tool, path, data.get("cwd") or "")
    pat = inp.get("pattern") if tool == "Glob" else inp.get("glob") if tool == "Grep" else None
    if isinstance(pat, str) and ".claude" in pat and not why:
        why = "no reads in ~/.claude (the token lives there)"
    if not why and isinstance(pat, str) and (pat.startswith(("/", "~")) or ".." in pat):
        why = check_path(tool, pat.split("*")[0] or "/", data.get("cwd") or "")
    return why


def main():
    try:
        data = json.load(sys.stdin)
        if not isinstance(data, dict):
            raise ValueError
    except (ValueError, AttributeError):
        print("blocked by box-guard: unreadable hook input", file=sys.stderr)
        return 2
    try:
        why = check(data)
    except Exception:
        print("blocked by box-guard: internal error", file=sys.stderr)
        return 2
    if why:
        print(f"blocked by box-guard: {why}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
