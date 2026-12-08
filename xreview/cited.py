"""cited.py: the files a diff cites, read at the PR head, for the reviewer (client side only).

Summary: the reviewer sees only the diff. When a PR states a fact that is
already on main and cites the file ("see `daybrief/model.py:6`", "[deploy log](../raw/system/x.md)"),
the reviewer could not open that file and flagged "claim has no source". This module finds such
citations in the ADDED lines of a diff, reads each cited file from the PR head commit with git
(never the working tree, so what is shown is exactly what gets merged), and builds one read-only
"Cited files (at PR head <sha>)" section that the gate sends as a source (brief
2026-11-17-reviewer-cited-files, the owner's "option 2").

What counts as a citation (added lines only):
  - a relative Markdown link [text](path) or [text](path#L6-L7), resolved from the file that
    holds the link; http(s)/mailto/anchor-only links are not files
  - a backticked repo path `dir/file.ext`, optionally `:6`, `:6-7`, or followed by "line 6" /
    "lines 6-7" (en dash too); tried from the repo root and from the holding file's folder
What is left out: files the diff itself changes (the reviewer sees them), paths outside the
repo, anything not a plain file at the head, binary files, secret-looking names (.env*, keys,
tokens, credentials), and every raw line that tools/content_check.py would refuse (with the deny
list when the machine has one, as content_check itself; without it a note says so): hidden with a
marker; the block, and then the whole section, is checked once more exactly as sent; still refused
= left out. The checker is loaded by absolute path from the checkout that holds this xreview/ and
only when tools/content_check.py and the tools modules it imports (briefings, common,
gitstore) there equal origin/main (the merge gate pins the same files); missing or not pinned = nothing included (fail closed).

Whole small files or nothing (simpler design of 21 Nov, the owner's option A of 22 Nov): a cited file up
to max_file_bytes is shown whole, a citation's lines are only a hint in its header; no line
windows, no numbering. One budget, min(max_total_bytes, the room left in the prompt), for the
intro, the file blocks and, when files were left out for size or count, one closing line
"N more cited files not shown (cap)" (no paths). Standard library only.
"""

import fnmatch
import os
import posixpath
import re
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import xreview_lib as X  # noqa: E402  (its SECRET_RE: key blocks, Cursor/GitHub keys)

MD_LINK = re.compile(r"\]\(\s*<?([^)\s>]+)>?(?:\s+\"[^\"]*\")?\s*\)")
TICK = re.compile(r"`([A-Za-z0-9_.][A-Za-z0-9_./-]*)(?::(\d+)(?:\s*[-–]\s*(\d+))?)?`"
                  r"(?:,?\s+lines?\s+(\d+)(?:\s*[-–]\s*(\d+))?)?")
ANCHOR = re.compile(r"^L(\d+)(?:-L?(\d+))?$")
SECRET_NAMES = (".env*", "*.env", ".netrc", "*.ppk", "id_dsa*", "*.pem", "*.key", "*.p12", "*.pfx", "*.kdbx",
                "id_rsa*", "id_ed25519*", "id_ecdsa*", "*secret*", "*token*", "*credential*",
                "*password*", "*passwd*", "known_hosts", "authorized_keys", "*.keystore")
SECRET_DIRS = {".ssh", ".gnupg", ".aws", ".config"}
SECTION = "Cited files (at PR head {sha})"
HIDDEN = "[line hidden by the content check]"
INTRO = ("Read-only copies of repo files the diff cites, taken from the PR head commit; they are "
         "already on the branch and not part of the change.\n\n")


def _clean(path: str, base: str) -> str | None:
    """A repo-relative POSIX path, or None (absolute, ~, outside the repo, empty)."""
    path = path.split("#", 1)[0].split("?", 1)[0]
    if not path or path.startswith(("/", "~", "\\")) or "\\" in path or "\0" in path:
        return None
    p = posixpath.normpath(posixpath.join(base, path))
    if p in (".", "") or p == ".." or p.startswith("../") or p.startswith("/"):
        return None
    return p


def _added(diff: str):
    """(file the line is in, text) for every added line. The file comes from the
    `diff --git a/<p> b/<p>` line; inside a hunk every "+" line is content, even one whose text
    starts with "++ " (it looks like a "+++ " header)."""
    cur, in_hunk = "", False
    for line in diff.splitlines():
        if line.startswith("diff --git "):
            cur, in_hunk = line.rsplit(" b/", 1)[-1] if " b/" in line else "", False
        elif line.startswith("@@"):
            in_hunk = True
        elif in_hunk and line.startswith("+"):
            yield cur, line[1:]


def _rng(a, b):
    if not a:
        return None
    a = int(a)
    b = int(b) if b else a
    return (min(a, b), max(a, b)) if a > 0 else None


def citations(diff: str) -> dict:
    """{path: [ranges]} cited in added lines; a range is (first, last) or None (whole file)."""
    out: dict = {}
    for src, text in _added(diff):
        base = posixpath.dirname(src)
        for m in MD_LINK.finditer(text):
            target = m.group(1)
            if re.match(r"^[a-z][a-z0-9+.-]*:", target, re.I) or target.startswith("#"):
                continue
            p = _clean(target, base)
            if p:
                frag = target.split("#", 1)[1] if "#" in target else ""
                am = ANCHOR.match(frag)
                out.setdefault(p, []).append(_rng(*am.groups()) if am else None)
        for m in TICK.finditer(text):
            if "/" not in m.group(1) and "." not in m.group(1):
                continue          # a bare word like `main` is not a path
            rng = _rng(m.group(2), m.group(3)) or _rng(m.group(4), m.group(5))
            # from the repo root, and from the holding file's folder (`model.py` in
            # daybrief/README.md); a candidate that is no file at the head is dropped later
            for p in {_clean(m.group(1), ""), _clean(m.group(1), base) if base else None} - {None}:
                out.setdefault(p, []).append(rng)
    return out


def secret_name(path: str) -> bool:
    parts = path.split("/")
    name = parts[-1].lower()
    return any(fnmatch.fnmatch(name, pat) for pat in SECRET_NAMES) or \
        any(d.lower() in SECRET_DIRS for d in parts[:-1])


# the content check and every tools module it imports, in load order (content_check imports
# briefings, which imports common and gitstore); the merge gate's trusted_tools pins the same files
PINNED = ("tools/common.py", "tools/gitstore.py", "tools/briefings.py",
          "tools/content_check.py")


def pinned(root: str, run=subprocess.run) -> bool:
    """True when the checker files in root are exactly origin/main's: tracked, no edits, none
    hidden (skip-worktree / assume-unchanged), no difference to origin/main (the check
    safe_merge's trusted_tools does for xreview/). Any git problem = False."""
    try:
        def g(*args):
            return run(["git", "--literal-pathspecs", "-C", root] + list(args),
                       capture_output=True, text=True, timeout=60)
        st = g("status", "--porcelain", "--", *PINNED)
        lv = g("ls-files", "-v", "--", *PINNED)
        df = g("diff", "--quiet", "origin/main", "--", *PINNED)
        tracked = [x for x in (lv.stdout or "").splitlines() if x.strip()]
        return st.returncode == 0 and not (st.stdout or "").strip() and lv.returncode == 0 and \
            len(tracked) == len(PINNED) and all(x.startswith("H ") for x in tracked) and \
            df.returncode == 0
    except Exception:   # noqa: BLE001
        return False


def _load(name: str, path: str):
    import importlib.util
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def load_checker(root: str | None = None, run=subprocess.run):
    """content_check.check_text with the deny list, loaded by absolute path from main's checkout
    (the folder that holds this xreview/), or None when those files are missing or not pinned to
    origin/main: then nothing is included (fail closed)."""
    root = root or os.path.dirname(HERE)
    if not pinned(root, run):
        return None
    names = [posixpath.basename(p)[:-3] for p in PINNED]
    saved, path = {n: sys.modules.get(n) for n in names}, list(sys.path)
    try:
        # each "from common import ..." inside them gets the pinned copy, nothing from sys.path
        for n, p in zip(names, PINNED):
            sys.modules[n] = _load(n, os.path.join(root, p))
        CC = sys.modules["content_check"]
        terms = CC.load_denylist(CC.denylist_path())
        deny = CC._deny_regex(terms) if terms else None

        def check(text):
            return bool(CC.check_text(text, deny)) or bool(X.SECRET_RE.search(text))
        check.deny_list = terms is not None   # without it, content_check also only warns
        return check
    except Exception:   # noqa: BLE001  any load problem: fail closed
        return None
    finally:
        sys.path[:] = path   # content_check adds its folder to sys.path
        for n, m in saved.items():
            if m is None:
                sys.modules.pop(n, None)
            else:
                sys.modules[n] = m


def _git(repo, args, run):
    # --literal-pathspecs: a cited path like ":!x" or "*" is a plain name, never pathspec magic
    return run(["git", "--literal-pathspecs", "-C", repo] + args, capture_output=True, timeout=60)


def blobs(repo: str, sha: str, paths: list, run=subprocess.run):
    """{path: (blob id, size)} for the paths that are plain files (mode 100644/100755) at sha,
    or None when git can't read the head (not a checkout, commit missing)."""
    if not paths:
        return {}
    r = _git(repo, ["ls-tree", "-l", "-z", sha, "--"] + paths, run)
    if r.returncode != 0:
        return None
    found = {}
    for rec in r.stdout.decode("utf-8", "replace").split("\0"):
        if "\t" not in rec:
            continue
        meta, name = rec.split("\t", 1)
        mode, kind, oid, size = meta.split()
        if kind == "blob" and mode in ("100644", "100755") and size.isdigit():
            found[name] = (oid, int(size))
    return found


def screen(text: str, checker) -> tuple:
    """(text, lines hidden): the raw text, line by line; every line the content check refuses (a
    commit sha looks like a key to it, a KEY=value line, a name on the deny list) is replaced by
    a marker. The checker sees exactly the lines that are sent (no numbering is added later)."""
    out, hidden = [], 0
    for line in text.split("\n"):
        if checker(line):
            out.append(HIDDEN)
            hidden += 1
        else:
            out.append(line)
    return "\n".join(out), hidden


def hint(ranges: list) -> str:
    """The citation as a header hint: "cited", "cited: line 6", "cited: lines 6-7, 40"."""
    spans = sorted({r for r in ranges if r})
    if not spans:
        return "cited"
    words = [f"{a}" if a == b else f"{a}-{b}" for a, b in spans]
    one = len(spans) == 1 and spans[0][0] == spans[0][1]
    return ("cited: line " if one else "cited: lines ") + ", ".join(words)


def capped_line(n: int) -> str:
    return f"{n} more cited file{'s' if n != 1 else ''} not shown (cap)\n"


def collect(diff: str, repo: str, sha: str, ccfg: dict, room: int,
            run=subprocess.run, checker=None, diff_files=()) -> dict:
    """{"source": {name, text} or None, "notes": [one line per cited path]}.
    room = the bytes the prompt can spare for this section (the caller's budget). A cited file is
    shown whole or not at all; the section is the intro, the file blocks and, when files were
    left out for size, one line "N more cited files not shown (cap)" (no paths), all within
    min(max_total_bytes, room)."""
    notes = []
    changed = set(diff_files)
    cites = {p: r for p, r in citations(diff).items() if p not in changed}
    if not cites or not ccfg.get("enabled"):
        return {"source": None, "notes": notes}
    if not X.diff_headers_ok(diff):   # a quoted or spaced path: the changed files can't be known
        return {"source": None, "notes": ["not included: a diff header can't be parsed"]}
    if not re.fullmatch(r"[0-9a-f]{7,64}", sha or ""):
        return {"source": None, "notes": ["not included: the head is not a commit id"]}
    if checker is None:
        checker = load_checker()
        if checker is not None and not getattr(checker, "deny_list", True):
            notes.append("deny list not found: names on it not checked (privacy rules still are)")
    if checker is None:
        return {"source": None, "notes": ["not included: the content check is missing or not "
                                          "pinned to origin/main"]}
    found = blobs(repo, sha, sorted(cites), run)
    if found is None:
        return {"source": None, "notes": notes + ["not included: git could not read the head"]}
    budget = min(int(ccfg["max_total_bytes"]), max(0, room))
    max_file, max_files = int(ccfg["max_file_bytes"]), int(ccfg["max_files"])
    blocks, capped, full = [], 0, False   # full: the budget is reached, every later file is counted

    def used(blocks):
        return len(INTRO.encode("utf-8")) + sum(len(b.encode("utf-8")) for _, b, _ in blocks)
    for p in sorted(cites):
        if p not in found:
            continue          # not a file at the head (a word that looked like a path): silent
        if secret_name(p):
            notes.append(f"{p}: not included (secret-like name)")
            continue
        oid, size = found[p]
        # caps that need no reading: the budget is spent, the file count, the per-file size
        if full or len(blocks) >= max_files or size > max_file:
            notes.append(f"{p}: not included (cap)")
            capped += 1
            continue
        r = _git(repo, ["cat-file", "blob", oid], run)
        try:
            text = r.stdout.decode("utf-8") if r.returncode == 0 else None
        except UnicodeDecodeError:
            text = None
        if text is None or "\0" in text:
            notes.append(f"{p}: not included (binary or unreadable)")
            continue
        text, hidden = screen(text.rstrip("\n"), checker)
        what = hint(cites[p]) + (f", {hidden} line(s) hidden by the content check" if hidden else "")
        block = f"=== {p} ({what}) ===\n{text}\n\n"
        if checker(block):    # the whole block, exactly as it is sent: still refused = left out
            notes.append(f"{p}: not included (content check)")
            continue
        if used(blocks) + len(block.encode("utf-8")) > budget:
            notes.append(f"{p}: not included (cap)")
            capped, full = capped + 1, True
            continue
        blocks.append((p, block, len(notes)))
        notes.append(f"{p}: included ({what})")
    # the cap line counts against the same budget: drop the last blocks until it fits
    while capped and blocks and used(blocks) + len(capped_line(capped)) > budget:
        p, _, i = blocks.pop()
        notes[i] = f"{p}: not included (cap)"
        capped += 1
    text = INTRO + "".join(b for _, b, _ in blocks) + (capped_line(capped) if capped else "")
    if not blocks and not capped:
        return {"source": None, "notes": notes}
    if len(text.encode("utf-8")) > budget:   # not even the cap line fits: no section
        return {"source": None, "notes": notes}
    if checker(text):   # the last check, on the exact bytes that are sent
        return {"source": None, "notes": notes + ["not included: the section failed its last check"]}
    return {"source": {"name": SECTION.format(sha=sha), "text": text}, "notes": notes}


def prompt_room(cfg: dict, *texts) -> int:
    """What the prompt can spare: the smaller provider limit minus the given texts and a
    reserve for the rules, earlier rounds and frames (config cited.prompt_reserve_bytes)."""
    lim = min(cfg["server"]["max_prompt_bytes"], cfg["claude"]["max_prompt_bytes"])
    return lim - sum(len((t or "").encode("utf-8")) for t in texts) \
        - int(cfg["cited"]["prompt_reserve_bytes"])
