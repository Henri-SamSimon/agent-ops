#!/usr/bin/env python3
"""Helper for box_job.sh private repo mode (path checks only; no git calls, no network).

  box_private.py list <list-file> <repo-dir>  -> the excluded paths for that repo, one per line
                                                  (exit 1: repo not listed; exit 2: bad list)
  box_private.py hit <excl>...   (stdin: NUL-separated paths) -> exit 1 and the first path
                                  that is an excluded path or lies under one (case-insensitive)
  box_private.py pick <excl>...  (stdin: `git ls-tree -r -z` records) -> only the records whose
                                  path is excluded, NUL-terminated (input for update-index)
  box_private.py paths <excl>... the same as pick, but writes only the paths
An excluded path "private/" or "private" matches "private" and everything under it; "desk/data.json" matches
that file. Matching ignores case (macOS file names ignore case; git tree names do not).
"""
import os
import re
import sys

OK_PATH = re.compile(r"[A-Za-z0-9._-]+(/[A-Za-z0-9._-]+)*/?")


def bad(msg):
    sys.stderr.write(msg + "\n")
    sys.exit(2)


def norm(e):
    return e.rstrip("/").lower()


def matches(path, excl):
    p = path.lower()
    return any(p == e or p.startswith(e + "/") for e in excl)


def read_list(list_file, repo_dir):
    repo_dir = os.path.realpath(repo_dir)
    home = os.path.expanduser("~")
    out = []
    with open(list_file) as f:
        for n, line in enumerate(f, 1):
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            parts = line.split()
            if len(parts) != 2:
                bad(f"bad list line {n}")
            repo, excl = parts
            if repo.startswith("~/"):
                repo = os.path.join(home, repo[2:])
            if not os.path.isabs(repo):
                bad(f"bad list line {n}: repo must be ~/... or absolute")
            if not OK_PATH.fullmatch(excl) or ".." in excl.split("/") or "." in excl.split("/"):
                bad(f"bad list line {n}: excluded path")
            if os.path.realpath(repo) == repo_dir:
                out.append(excl)
    return out


def main(argv):
    if len(argv) >= 2 and argv[1] == "list" and len(argv) == 4:
        try:
            ex = read_list(argv[2], argv[3])
        except OSError:
            bad("cannot read the private list")
        if not ex:
            return 1
        print("\n".join(ex))
        return 0
    if len(argv) >= 3 and argv[1] in ("hit", "pick", "paths"):
        excl = [norm(e) for e in argv[2:]]
        data = sys.stdin.buffer.read().split(b"\0")
        for rec in data:
            if not rec:
                continue
            s = rec.decode("utf-8", "surrogateescape")
            path = s.split("\t", 1)[1] if argv[1] != "hit" else s
            if matches(path, excl):
                if argv[1] == "hit":
                    print(path)
                    return 1
                out = rec if argv[1] == "pick" else rec.split(b"\t", 1)[1]
                sys.stdout.buffer.write(out + b"\0")
        return 0
    sys.exit("usage: box_private.py list <file> <repo> | hit|pick|paths <excl>...")


if __name__ == "__main__":
    sys.exit(main(sys.argv))
