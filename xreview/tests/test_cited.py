"""Verifier for cited.py: the files a diff cites, read at the PR head (brief
2026-11-17-reviewer-cited-files; simpler design, brief 2026-11-22-reviewer-cited-files-v2,
points 1-4 each have a test_pointN). Path extraction, caps, the secret skip, the prompt section,
the gate and review wiring, and the selftest case (a sourced claim gets no "no source" must).
Real git in a temp repo, no network, no real models.

Run: python3 -m unittest discover -s xreview/tests -q
"""

import contextlib
import io
import json
import os
import posixpath
import shutil
import subprocess
import sys
import tempfile
import types
import unittest
import unittest.mock

HERE = os.path.dirname(os.path.abspath(__file__))
XR = os.path.dirname(HERE)
sys.path.insert(0, XR)
sys.path.insert(0, HERE)

import cited as C  # noqa: E402
import xreview as CLI  # noqa: E402
import xreview_lib as X  # noqa: E402
import test_xreview as T  # noqa: E402  (module only: its classes are not re-collected here)

CCFG = {"enabled": True, "max_files": 12, "max_file_bytes": 16000, "max_total_bytes": 40000,
        "prompt_reserve_bytes": 30000}
CLEAN = lambda text: []  # noqa: E731  a content check that finds nothing


def git(repo, *args):
    return subprocess.run(["git", "-C", repo] + list(args), capture_output=True, text=True,
                          check=True).stdout.strip()


def make_repo(files: dict) -> tuple:
    repo = tempfile.mkdtemp(prefix="cited-test-")
    git(repo, "init", "-q")
    git(repo, "config", "user.email", "t@example.invalid")
    git(repo, "config", "user.name", "t")
    for path, text in files.items():
        full = os.path.join(repo, path)
        os.makedirs(os.path.dirname(full), exist_ok=True)
        mode = "wb" if isinstance(text, bytes) else "w"
        with open(full, mode) as f:
            f.write(text)
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "x")
    return repo, git(repo, "rev-parse", "HEAD")


def diff_adding(path, *lines):
    return (f"diff --git a/{path} b/{path}\n--- a/{path}\n+++ b/{path}\n@@ -1,1 +1,2 @@\n ctx\n"
            + "".join(f"+{x}\n" for x in lines))


MODEL = "".join(f"line {n} of a file, padded out\n" for n in range(1, 201))   # about 6 KB


class Extract(unittest.TestCase):
    def test_backticks_links_and_ranges(self):
        d = diff_adding("wiki/catalog/x.md",
                        "see `daybrief/model.py:6` and `mergegate/safe_merge.py` lines 6–7",
                        "and `xreview/cited.py:10-12`, [log](../../raw/system/d.md)",
                        "and [code](../../loop/loop.py#L5-L9) [web](https://example.org/a.md)",
                        "[mail](mailto:x@y.z) [top](#heading) `main` `--flag`")
        got = C.citations(d)
        self.assertEqual(got["daybrief/model.py"], [(6, 6)])
        self.assertEqual(got["mergegate/safe_merge.py"], [(6, 7)])
        self.assertEqual(got["xreview/cited.py"], [(10, 12)])
        self.assertEqual(got["raw/system/d.md"], [None])
        self.assertEqual(got["loop/loop.py"], [(5, 9)])
        roots = {"daybrief/model.py", "mergegate/safe_merge.py", "xreview/cited.py",
                 "raw/system/d.md", "loop/loop.py"}
        # plus the same backticked paths from the holding folder; nothing from urls or `main`
        self.assertEqual(set(got) - roots, {f"wiki/catalog/{p}" for p in (
            "daybrief/model.py", "mergegate/safe_merge.py", "xreview/cited.py")})

    def test_backtick_also_from_the_holding_folder(self):
        got = C.citations(diff_adding("daybrief/README.md", "see `model.py:6`"))
        self.assertEqual(got, {"model.py": [(6, 6)], "daybrief/model.py": [(6, 6)]})

    def test_a_plus_plus_line_inside_a_hunk_is_content(self):
        d = ("diff --git a/wiki/x.md b/wiki/x.md\n--- a/wiki/x.md\n+++ b/wiki/x.md\n@@ -1 +1,3 @@\n"
             "+++ b/other/fake.md\n+[log](../raw/system/d.md)\n")
        self.assertEqual(C.citations(d), {"raw/system/d.md": [None]})

    def test_only_added_lines(self):
        d = ("diff --git a/a.md b/a.md\n--- a/a.md\n+++ b/a.md\n@@ -1,2 +1,2 @@\n"
             " `kept/ctx.py`\n-`removed/old.py`\n+`added/new.py`\n")
        self.assertEqual(set(C.citations(d)), {"added/new.py"})

    def test_paths_outside_the_repo_are_dropped(self):
        d = diff_adding("a.md", "`/etc/passwd` `~/.ssh/id_rsa` [up](../../../outside.md)",
                        "`../x.py` `a/../../b.py`")
        self.assertEqual(C.citations(d), {})

    def test_secret_like_names(self):
        for p in (".env", "x/.env.local", ".envrc", "a/.env_local", ".netrc", "k/id_dsa", "k/x.ppk", "daybrief/daybrief.env", "k/server.pem", "id_rsa",
                  "x/my_token.txt", "a/.ssh/config", "creds/credentials.json"):
            self.assertTrue(C.secret_name(p), p)
        for p in ("daybrief/daybrief.env.example.md", "daybrief/model.py", "raw/system/d.md"):
            self.assertFalse(C.secret_name(p), p)


class Collect(unittest.TestCase):
    def setUp(self):
        self.repo, self.sha = make_repo({
            "daybrief/model.py": MODEL, "raw/system/d.md": "deployed 16 Nov\n",
            "daybrief/daybrief.env": "X=1\n", "bin/blob.dat": b"\x00\x01\x02",
            "dir/inner.md": "inner\n"})
        self.addCleanup(shutil.rmtree, self.repo, True)

    def run_collect(self, diff, ccfg=None, room=10 ** 6, checker=CLEAN, files=()):
        return C.collect(diff, self.repo, self.sha, ccfg or CCFG, room, checker=checker,
                         diff_files=files)

    def test_point1_whole_file_line_only_a_hint(self):
        got = self.run_collect(diff_adding("wiki/x.md", "`daybrief/model.py:100`",
                                           "[log](../raw/system/d.md)"))
        text = got["source"]["text"]
        self.assertEqual(got["source"]["name"], f"Cited files (at PR head {self.sha})")
        self.assertIn("=== daybrief/model.py (cited: line 100) ===\n" + MODEL, text)
        self.assertNotIn("100: line", text)               # no numbering, no windows
        self.assertIn("=== raw/system/d.md (cited) ===\ndeployed 16 Nov\n", text)
        self.assertEqual(C.hint([(6, 7), (40, 40), None]), "cited: lines 6-7, 40")

    def test_point1_bigger_file_is_never_read(self):
        reads = []

        def run(argv, **kw):
            if "cat-file" in argv:
                reads.append(argv[-1])
            return subprocess.run(argv, **kw)
        got = C.collect(diff_adding("x.md", "`daybrief/model.py:6`"), self.repo, self.sha,
                        dict(CCFG, max_file_bytes=len(MODEL) - 1), 10 ** 6, run=run,
                        checker=CLEAN)
        self.assertEqual(reads, [])
        self.assertEqual(got["notes"], ["daybrief/model.py: not included (cap)"])
        self.assertEqual(got["source"]["text"], C.INTRO + "1 more cited file not shown (cap)\n")
        self.assertNotIn("line 1 of", got["source"]["text"])

    @unittest.skipUnless(os.path.exists(os.path.join(os.path.dirname(XR), "daybrief", "model.py")),
                         "showcase copy: the private daybrief module is not included")
    def test_default_cap_fits_daybrief_model(self):
        cfg = X.load_config(os.path.join(XR, "config.json"))
        self.assertEqual(cfg["cited"]["max_file_bytes"], 16000)
        with open(os.path.join(os.path.dirname(XR), "daybrief", "model.py"), "rb") as f:
            self.assertLessEqual(len(f.read()), cfg["cited"]["max_file_bytes"])

    def test_file_at_the_head_not_the_worktree(self):
        with open(os.path.join(self.repo, "raw/system/d.md"), "w") as f:
            f.write("CHANGED LOCALLY\n")
        text = self.run_collect(diff_adding("x.md", "`raw/system/d.md`"))["source"]["text"]
        self.assertIn("deployed 16 Nov", text)
        self.assertNotIn("CHANGED LOCALLY", text)

    def test_skips_diff_files_missing_dirs_binary_and_secret_names(self):
        got = self.run_collect(diff_adding("x.md", "`daybrief/model.py:3` `raw/system/d.md`",
                                           "`no/such.py` `dir` `bin/blob.dat` `daybrief/daybrief.env`"),
                               files=["daybrief/model.py"])
        notes = "\n".join(got["notes"])
        self.assertNotIn("model.py", notes)               # in the diff: the reviewer sees it
        self.assertNotIn("no/such.py", notes)             # not at the head: silent
        self.assertIn("bin/blob.dat: not included (binary or unreadable)", notes)
        self.assertIn("daybrief/daybrief.env: not included (secret-like name)", notes)
        for left_out in ("X=1", "daybrief.env", "blob.dat"):
            self.assertNotIn(left_out, got["source"]["text"])
        self.assertIn("raw/system/d.md: included", notes)

    def test_point3_one_list_one_budget_no_paths_in_the_cap_line(self):
        d = diff_adding("x.md", "`daybrief/model.py:50` `raw/system/d.md` `dir/inner.md`")
        got = self.run_collect(d, dict(CCFG, max_files=1))
        self.assertEqual(sum(": included (" in n for n in got["notes"]), 1)
        self.assertTrue(got["source"]["text"].endswith("2 more cited files not shown (cap)\n"))
        for p in ("raw/system/d.md", "dir/inner.md"):     # capped paths are never named
            self.assertNotIn(p, got["source"]["text"])
        # the budget is reached at model.py (sorted first): it and every later file are counted
        got = self.run_collect(d, dict(CCFG, max_total_bytes=len(C.INTRO) + 200))
        self.assertEqual(got["notes"], ["daybrief/model.py: not included (cap)",
                                        "dir/inner.md: not included (cap)",
                                        "raw/system/d.md: not included (cap)"])
        self.assertEqual(got["source"]["text"], C.INTRO + "3 more cited files not shown (cap)\n")
        got = self.run_collect(d, room=0)                 # no room left in the prompt
        self.assertIsNone(got["source"])
        self.assertTrue(all("not included (cap)" in n for n in got["notes"]))

    def test_point3_the_cap_line_fits_the_budget(self):
        files = {f"many/f{i:03}.md": f"text {i}\n" * 30 for i in range(60)}
        repo, sha = make_repo(files)
        self.addCleanup(shutil.rmtree, repo, True)
        d = diff_adding("x.md", *(f"`{p}`" for p in files))

        def size(got):
            return len(got["source"]["text"].encode()) if got["source"] else 0
        got = None
        for budget in (100, 200, 300, 400, 1000, 5000):
            for ccfg, room in ((dict(CCFG, max_total_bytes=budget, max_files=100), 10 ** 6),
                               (dict(CCFG, max_files=100), budget)):
                got = C.collect(d, repo, sha, ccfg, room, checker=CLEAN)
                self.assertLessEqual(size(got), budget, budget)
                if got["source"]:
                    shown = got["source"]["text"].count("=== many/")
                    self.assertTrue(got["source"]["text"].endswith(
                        f"{60 - shown} more cited files not shown (cap)\n"), budget)
        self.assertIn("more cited files not shown (cap)", got["source"]["text"])

    def test_unparsable_header_or_missing_deny_list(self):
        d = 'diff --git "a/sp ace.md" "b/sp ace.md"\n+++ "b/sp ace.md"\n@@ -1 +1 @@\n+`raw/system/d.md`\n'
        got = self.run_collect(d)
        self.assertIsNone(got["source"])
        self.assertEqual(got["notes"], ["not included: a diff header can't be parsed"])
        check = lambda t: []  # noqa: E731
        check.deny_list = False
        with unittest.mock.patch.object(C, "load_checker", return_value=check):
            got = C.collect(diff_adding("x.md", "`raw/system/d.md`"), self.repo, self.sha, CCFG,
                            10 ** 6)
        self.assertIn("deny list not found: names on it not checked (privacy rules still are)",
                      got["notes"])
        self.assertIsNotNone(got["source"])

    def test_pathspec_magic_is_a_plain_name(self):
        got = self.run_collect(diff_adding("x.md", "[x](:!foo) [y](*) `raw/system/d.md`"))
        self.assertIn("raw/system/d.md: included (cited)", got["notes"])

    def test_git_cannot_read_the_head(self):
        got = C.collect(diff_adding("x.md", "`raw/system/d.md`"), self.repo, "f" * 40, CCFG,
                        10 ** 6, checker=CLEAN)
        self.assertIsNone(got["source"])
        self.assertEqual(got["notes"], ["not included: git could not read the head"])

    def test_files_past_the_count_are_never_read(self):
        reads = []

        def run(argv, **kw):
            if "cat-file" in argv:
                reads.append(argv[-1])
            return subprocess.run(argv, **kw)
        d = diff_adding("x.md", "`daybrief/model.py:50` `raw/system/d.md` `dir/inner.md`")
        C.collect(d, self.repo, self.sha, dict(CCFG, max_files=1), 10 ** 6, run=run,
                  checker=CLEAN)
        self.assertEqual(len(reads), 1)          # after the first file, no more reads

    def test_disabled_or_bad_head(self):
        d = diff_adding("x.md", "`raw/system/d.md`")
        self.assertIsNone(self.run_collect(d, dict(CCFG, enabled=False))["source"])
        got = C.collect(d, self.repo, "--output=/tmp/x", CCFG, 10 ** 6, checker=CLEAN)
        self.assertIsNone(got["source"])

    def test_point2_raw_lines_hidden_and_whole_block_checked(self):
        flag = lambda t: ["bad"] if "SECRETLINE" in t else []  # noqa: E731
        repo, sha = make_repo({"a/b.md": "ok one\nSECRETLINE here\nok two\n"})
        self.addCleanup(shutil.rmtree, repo, True)
        d = diff_adding("x.md", "`a/b.md`")
        got = C.collect(d, repo, sha, CCFG, 10 ** 6, checker=flag)
        text = got["source"]["text"]
        self.assertNotIn("SECRETLINE", text)
        self.assertIn("ok one\n[line hidden by the content check]\nok two\n", text)
        self.assertIn("1 line(s) hidden", got["notes"][0])
        whole = lambda t: ["bad"] if "ok one\n" in t else []  # noqa: E731  refused only as a whole
        got = C.collect(d, repo, sha, CCFG, 10 ** 6, checker=whole)
        self.assertIsNone(got["source"])
        self.assertIn("a/b.md: not included (content check)", got["notes"])

    def test_point2_the_check_sees_exactly_the_sent_bytes(self):
        """#188 round-3 must: every string the checker is given is either one raw line of the
        file or a part of the section exactly as sent; every sent line was checked as it is."""
        repo, sha = make_repo({"a/b.md": "alpha\nbeta\n", "c/d.md": "gamma\n"})
        self.addCleanup(shutil.rmtree, repo, True)
        seen = []

        def spy(t):
            seen.append(t)
            return []
        got = C.collect(diff_adding("x.md", "`a/b.md:2` `c/d.md`"), repo, sha, CCFG, 10 ** 6,
                        checker=spy)
        text = got["source"]["text"]
        self.assertIn(text, seen)                          # the whole section, as sent
        for line in ("alpha", "beta", "gamma"):
            self.assertIn(line, seen)                      # the raw lines, nothing prefixed
        for t in seen:
            self.assertIn(t, text)                         # nothing checked that isn't sent
        for line in text.split("\n"):
            if line and not line.startswith("=== ") and line not in C.INTRO:
                self.assertIn(line, seen)

    def test_point4_checker_not_pinned_includes_nothing(self):
        """#188 round-3 must: a checker that is missing or not pinned to origin/main = nothing."""
        d = diff_adding("x.md", "`raw/system/d.md`")
        with unittest.mock.patch.object(C, "pinned", return_value=False):
            self.assertIsNone(C.load_checker())
            got = C.collect(d, self.repo, self.sha, CCFG, 10 ** 6)
        self.assertIsNone(got["source"])
        self.assertEqual(got["notes"], ["not included: the content check is missing or not "
                                        "pinned to origin/main"])
        with unittest.mock.patch.object(C, "pinned", return_value=True):
            self.assertIsNone(C.load_checker(root=self.repo))   # pinned but no tools/: None

    @unittest.skipUnless(os.path.exists(os.path.join(os.path.dirname(XR), "tools", "content_check.py")),
                         "showcase copy: the private content check is not included")
    def test_real_content_check_hides_a_key_line(self):
        with unittest.mock.patch.object(C, "pinned", return_value=True):
            check = C.load_checker()
        self.assertIsNotNone(check, "tools/content_check.py must load from the repo")
        for n in ("common", "gitstore", "briefings", "content_check"):   # nothing left behind
            self.assertNotIn(n, sys.modules)
        key = "API_KEY=" + "abc123" * 6
        repo, sha = make_repo({"a/c.md": f"fine\n{key}\nalso fine\n"})
        self.addCleanup(shutil.rmtree, repo, True)
        got = C.collect(diff_adding("x.md", "`a/c.md`"), repo, sha, CCFG, 10 ** 6, checker=check)
        self.assertNotIn(key, got["source"]["text"])
        self.assertIn("also fine", got["source"]["text"])


class Pinned(unittest.TestCase):
    """cited.pinned: tools/content_check.py and briefings.py equal origin/main, unedited."""

    @unittest.skipUnless(os.path.exists(os.path.join(os.path.dirname(XR), "tools", "content_check.py")),
                         "showcase copy: the private content check is not included")
    def test_pinned_covers_every_tools_import(self):
        """A new tools import inside the pinned files must be pinned too (it would load from
        sys.path, unpinned): every top-level import that names a tools module is in PINNED."""
        import ast
        repo = os.path.dirname(XR)
        local = {f[:-3] for f in os.listdir(os.path.join(repo, "tools")) if f.endswith(".py")}
        pinned = {posixpath.basename(p)[:-3] for p in C.PINNED}
        for p in C.PINNED:
            with open(os.path.join(repo, p), encoding="utf-8") as f:
                tree = ast.parse(f.read())
            for node in ast.walk(tree):
                names = [a.name for a in node.names] if isinstance(node, ast.Import) else \
                    [node.module or ""] if isinstance(node, ast.ImportFrom) else []
                for n in names:
                    self.assertFalse(n.split(".")[0] in local and n.split(".")[0] not in pinned,
                                     f"{p} imports tools/{n}.py, which PINNED misses")

    def setUp(self):
        files = {p: "A = 1\n" for p in C.PINNED}
        self.repo, sha = make_repo(dict(files, **{"other.md": "x\n"}))
        self.addCleanup(shutil.rmtree, self.repo, True)
        git(self.repo, "update-ref", "refs/remotes/origin/main", sha)

    def test_clean_checkout_is_pinned(self):
        self.assertTrue(C.pinned(self.repo))
        with open(os.path.join(self.repo, "other.md"), "w") as f:
            f.write("an edit elsewhere does not matter\n")
        self.assertTrue(C.pinned(self.repo))

    def test_edit_commit_hidden_or_missing_is_not_pinned(self):
        cc = os.path.join(self.repo, "tools/content_check.py")
        with open(cc, "w") as f:
            f.write("A = 2\n")
        self.assertFalse(C.pinned(self.repo))                         # uncommitted edit
        git(self.repo, "commit", "-qam", "weaker check")
        self.assertFalse(C.pinned(self.repo))                         # committed, not on main
        git(self.repo, "reset", "-q", "--hard", "origin/main")
        git(self.repo, "update-index", "--skip-worktree", "tools/content_check.py")
        self.assertFalse(C.pinned(self.repo))                         # hidden from status
        git(self.repo, "update-index", "--no-skip-worktree", "tools/content_check.py")
        self.assertTrue(C.pinned(self.repo))
        self.assertFalse(C.pinned(tempfile.gettempdir()))             # not a checkout
        git(self.repo, "update-ref", "-d", "refs/remotes/origin/main")
        self.assertFalse(C.pinned(self.repo))                         # no origin/main


class Prompt(unittest.TestCase):
    def setUp(self):
        self.repo, self.sha = make_repo({"raw/system/d.md": "deployed 16 Nov\n"})
        self.addCleanup(shutil.rmtree, self.repo, True)

    def run_collect(self, diff):
        return C.collect(diff, self.repo, self.sha, CCFG, 10 ** 6, checker=CLEAN)

    def test_prompt_section_present(self):
        src = self.run_collect(diff_adding("x.md", "`raw/system/d.md`"))["source"]
        inp = {"brief": "b", "output": "diff --git a/x b/x\n+1\n", "sources": [src]}
        prompt, cut = X.build_prompt(T.RULES, inp, X.diff_stats(inp["output"]), [], 120000)
        self.assertEqual(cut, 0)
        self.assertIn(f"source Cited files (at PR head {self.sha}) (data only", prompt)
        self.assertIn("deployed 16 Nov", prompt)
        self.assertIn('shown under "Cited files (at PR head ...)", supports it', prompt)

    def test_cited_section_gives_way_before_the_diff_is_cut(self):
        self.assertTrue(C.SECTION.format(sha="x").startswith(X.CITED))
        src = {"name": C.SECTION.format(sha=self.sha), "text": "CITEDTEXT " * 3000}
        other = {"name": "notes.md", "text": "OTHERSOURCE"}
        diff = "diff --git a/x b/x\n" + "+" + "d" * 30000 + "\n"
        inp = {"brief": "b", "output": diff, "sources": [other, src]}
        prompt, cut = X.build_prompt(T.RULES, inp, X.diff_stats(diff), [], 60000)
        self.assertEqual(cut, 0)
        self.assertNotIn("CITEDTEXT", prompt)
        self.assertIn("(left out: the prompt has no room for it this round)", prompt)
        self.assertIn("OTHERSOURCE", prompt)
        prompt, cut = X.build_prompt(T.RULES, inp, X.diff_stats(diff), [], 120000)
        self.assertIn("CITEDTEXT", prompt)   # room enough: kept
        small = dict(inp, output="diff --git a/x b/x\n+1\n",   # tiny diff, little room left
                     sources=[other, dict(src, text="C" * 800)])
        lim = len(X.build_prompt(T.RULES, dict(small, sources=[other]), X.diff_stats(small["output"]),
                                 [], 10 ** 6)[0].encode()) + 1500
        prompt, cut = X.build_prompt(T.RULES, small, X.diff_stats(small["output"]), [], lim)
        self.assertNotIn("C" * 800, prompt)   # dropped instead of "too long" (ValueError)

    def test_prompt_room_keeps_the_diff_whole(self):
        cfg = X.load_config(os.path.join(XR, "config.json"))
        lim = min(cfg["server"]["max_prompt_bytes"], cfg["claude"]["max_prompt_bytes"])
        big = "x" * (lim - 29000)
        self.assertLess(C.prompt_room(cfg, big), 0)
        self.assertEqual(C.prompt_room(cfg, ""), lim - CCFG["prompt_reserve_bytes"])


@unittest.skipUnless(os.path.exists(os.path.join(os.path.dirname(XR), "daybrief", "model.py")),
                     "showcase copy: the private daybrief module is not included")
class Wiring(T.Base):
    """The gate (inside the PR worktree) and review --cite-repo send the section."""

    def setUp(self):
        super().setUp()
        self.model = T.rd(os.path.join(os.path.dirname(XR), "daybrief", "model.py"))
        self.repo, self.sha = make_repo({"daybrief/model.py": self.model})
        self.addCleanup(shutil.rmtree, self.repo, True)
        # the real content check, as from main's checkout (a test clone may have no origin/main;
        # pinned() itself is tested in Pinned)
        p = unittest.mock.patch.object(C, "pinned", return_value=True)
        p.start()
        self.addCleanup(p.stop)

    def gh_run(self, diff, sent):
        def run(argv, **kw):
            if argv[0] == "gh":
                out = diff if argv[2] == "diff" else \
                    json.dumps([{"number": 57}]) if argv[2] == "list" else \
                    json.dumps({"title": "T", "body": "spec", "headRefOid": self.sha,
                                "headRefName": "feat/x"})
                return types.SimpleNamespace(returncode=0, stdout=out, stderr="")
            if argv[-1] == "features":
                return types.SimpleNamespace(returncode=0, stdout=X.features_line() + "\n", stderr="")
            sent.append(json.loads(kw["input"]))
            res = {"verdict": "PASS", "findings": [], "note": "a\nb",
                   "history_labels_read": sent[-1].get("history_labels")}
            return types.SimpleNamespace(returncode=0, stdout=json.dumps(res), stderr="")
        return run

    def test_gate_sends_the_cited_section(self):
        sent, said = [], []
        d = diff_adding("wiki/x.md", "config order (`daybrief/model.py:6`)")
        args = types.SimpleNamespace(pr=57, spec=None, rework_round=0, risk="HIGH",
                                     security=False, tier=None, record_dir=None)
        old = os.getcwd()
        os.chdir(self.repo)
        try:
            with contextlib.redirect_stderr(io.StringIO()):
                rc = CLI.gate(args, X.load_config(self.cfg_path), run=self.gh_run(d, sent),
                              out=said.append)
        finally:
            os.chdir(old)
        self.assertEqual(rc, 0)
        (src,) = sent[0]["sources"]
        self.assertEqual(src["name"], f"Cited files (at PR head {self.sha})")
        self.assertIn("=== daybrief/model.py (cited: line 6", src["text"])
        self.assertIn("Config order: DEFAULTS, then the env file", src["text"])
        self.assertIn(self.model.splitlines()[-1], src["text"])   # the whole file
        self.assertTrue(any(x.startswith("xreview: cited daybrief/model.py: included (cited: line 6")
                            for x in said), said)

    def test_gate_outside_a_checkout_sends_none(self):
        sent = []
        d = diff_adding("wiki/x.md", "(`daybrief/model.py:6`)")
        args = types.SimpleNamespace(pr=57, spec=None, rework_round=0, risk="HIGH",
                                     security=False, tier=None, record_dir=None)
        old = os.getcwd()
        os.chdir(self.tmp)   # not a git repo
        try:
            with contextlib.redirect_stderr(io.StringIO()):
                rc = CLI.gate(args, X.load_config(self.cfg_path), run=self.gh_run(d, sent),
                              out=lambda *_: None)
        finally:
            os.chdir(old)
        self.assertEqual(rc, 0)
        self.assertNotIn("sources", sent[0])

    def test_review_cite_repo_with_head(self):
        out_file = os.path.join(self.tmp, "out.diff")
        brief = os.path.join(self.tmp, "brief.md")
        T.wr(out_file, diff_adding("wiki/x.md", "see `daybrief/model.py:6`"))
        T.wr(brief, "b")
        said = []
        with contextlib.redirect_stdout(io.StringIO()):
            rc = CLI.main(["review", "--tier", "light", "--label", "cite-t", "--round", "1",
                           "--brief", brief, "--output", out_file, "--cite-repo", self.repo,
                           "--local"], config_path=self.cfg_path,
                          calls=self.fake_calls({"single": T.answer()}))
        self.assertEqual(rc, 0)
        # critic first (25 Nov): [0] = the Claude canary, [1] = the critic's review
        (_, canary), (_, prompt) = self.prompts
        self.assertEqual(canary, "Reply OK")
        self.assertIn(f"source Cited files (at PR head {self.sha})", prompt)
        self.assertIn("=== daybrief/model.py (cited: line 6", prompt)
        self.assertIn("Config order: DEFAULTS", prompt)


class SelftestCase(T.Base):
    """The sourced-claim sample: without the cited section the (fake) reviewer flags "no
    source"; with it, PASS. The worker test runs it with the section (expected.json PASS)."""

    def test_sourced_claim_needs_the_section(self):
        job = self.job("sourced-claim", sources=[])
        r = self.run_job(job, job_id="nosrc")
        self.assertEqual(r["verdict"], "FIX")
        self.assertEqual(r["findings"][0]["kind"], "facts")
        r = self.run_job(self.job("sourced-claim", label="t_2"), job_id="withsrc")
        self.assertEqual((r["verdict"], r["findings"]), ("PASS", []))

if __name__ == "__main__":
    unittest.main()
