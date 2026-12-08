"""Tests for box-guard.py (the worker box PreToolUse hook). Run: python3 -I test_box_guard.py"""
import json
import os
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
GUARD = os.path.join(HERE, "box-guard.py")


def run(data, raw=None):
    inp = raw if raw is not None else json.dumps(data)
    p = subprocess.run([sys.executable, "-I", GUARD], input=inp, capture_output=True, text=True)
    return p.returncode


class Bash(unittest.TestCase):
    def code(self, cmd):
        return run({"tool_name": "Bash", "tool_input": {"command": cmd}, "cwd": "/tmp"})

    def test_blocked(self):
        for cmd in ["sudo ls", "ls && su root", "ssh x", "curl https://x", "/usr/bin/wget x",
                    "git push origin x", "git remote add o url", "git config core.hooksPath x",
                    "git -c core.pager=x log", "git clone https://x", "git fetch /etc",
                    "cat ~/.claude/settings.json", "cat /proc/self/environ", "printenv",
                    "env | head", "crontab -l", "systemctl --user start x", "nohup x &",
                    "echo x >> ~/.bashrc", "cp x ~/.local/bin/claude", "s\"u\"do ls",
                    "$'\\x73udo' ls", "cat ~/.claude.json", "git submodule add x",
                    "gh pr me" + "rge 1", "gh auth token", "/usr/bin/gh api x", "git push --force origin x",
                    "git push origin HEAD:main", "git -C x push", "git -C . --work-tree=. push", "git -C 'my dir' push",
                    "git -C 'a b' config user.name x", "git -C x -c k=v status", "cat ~/.claude/.credentials.json",
                    "ls /home/you/.claude", "git --no-pager config -l", "cat ~/.config/gh/hosts.yml", "cat ~/.git-credentials",
                    "ls && git push", "x; git -C y push", "$(git push)", "FOO=1 git push", "env git push x",
                    "xargs git push", "ls\ngit push", "(git config -l)", "env gh auth status",
                    "ls && ssh x", "x; curl y", "$(wget z)", "x | sudo tee y", "ls; nohup x &",
                    "/usr/bin/env | head", "x && printenv HOME",
                    'git commit -m "$(curl x)"', 'git commit -m "$(git push)"',
                    'git commit -m "a `wget z` b"', 'git commit -m "$(git push origin x)"',
                    "git commit -m \"$(bash -c 'curl y')\"", "git commit -m \"$(sh -c 'git push origin x')\"",
                    "ls; bash -c 'curl y'", "x | /bin/sh",
                    "echo `cp x ~/.bashrc`", "cp x ~/{.bashrc,.zshrc}", "cp x ${HOME}/.local/bin/claude",
                    'cp x "${HOME}"/.local/bin/claude', "cp x ~/.bashrc.d/x", "cp x ~you/.local/bin/c",
                    'eval "curl x"', 'ksh -c "curl x"', "busybox sh -c x"]:
            with self.subTest(cmd=cmd):
                self.assertEqual(self.code(cmd), 2)

    def test_allowed(self):
        for cmd in ["git status", "git add -A", "git commit -m 'wiki: fix links'", "git diff HEAD",
                    "ls -la", "grep -rn profile wiki", "grep gh notes.md", "git commit -m 'fix config loader'",
                    "git commit -m 'push base'", "git log -- config.py", "git -C sub status",
                    "git diff HEAD -- src/submodule.py", "python3 tools/wiki_lint.py --repo .",
                    "cat wiki/log.md", "python3 -m unittest discover -s tools/tests",
                    "box-run-worker --profile web x",
                    "git commit -m 'note: gh and git push stay on the Mac'",
                    "git commit -m 'drop git config call'", "git commit -m 'remove git push step'",
                    "grep -n 'git submodule' notes.md",
                    "git commit -m 'add env var for X'", "git commit -m 'fix ssh config'",
                    "git commit -m 'drop curl call'", "grep -rn curl scripts", "grep -rn ssh .",
                    "git commit -m 'no nohup, no sudo'", "grep -E 'ssh|curl' scripts",
                    "grep -rn 'curl\\|wget' .", "grep -E 'PATH|env' x",
                    "git commit -m 'docs & ssh config'", 'git commit -m "fix; gh call"',
                    "git add models/user.profile.py", "cat src/user.profile.ts",
                    "grep -rn x app.profile.json", "git commit -m 'do not use sudo here'"]:
            with self.subTest(cmd=cmd):
                self.assertEqual(self.code(cmd), 0)


class Paths(unittest.TestCase):
    def setUp(self):
        self.d = os.path.realpath(tempfile.mkdtemp())

    def code(self, tool, path):
        return run({"tool_name": tool, "tool_input": {"file_path": path}, "cwd": self.d})

    def test_reads(self):
        self.assertEqual(self.code("Read", "wiki/log.md"), 0)
        self.assertEqual(self.code("Read", ".claude/settings.json"), 2)   # name pattern
        self.assertEqual(self.code("Read", os.path.expanduser("~/.claude/x.md")), 2)
        self.assertEqual(self.code("Read", "/proc/self/environ"), 2)
        self.assertEqual(run({"tool_name": "Grep", "tool_input": {"path": os.path.expanduser("~/.claude")},
                              "cwd": self.d}), 2)

    def test_writes(self):
        self.assertEqual(self.code("Write", "wiki/new.md"), 0)
        self.assertEqual(self.code("Edit", os.path.join(self.d, "a.md")), 0)
        self.assertEqual(self.code("Write", "../outside.md"), 2)
        self.assertEqual(self.code("Edit", "/etc/hosts"), 2)
        self.assertEqual(run({"tool_name": "Write", "tool_input": {"file_path": "a.md"}}), 2)  # no cwd

    def test_grep_glob(self):
        self.assertEqual(run({"tool_name": "Grep", "tool_input": {"path": self.d, "glob": ".claude/*.json"},
                              "cwd": self.d}), 2)
        self.assertEqual(run({"tool_name": "Glob", "tool_input": {"pattern": "/home/you/.cl*/.claude/x"},
                              "cwd": self.d}), 2)

    def test_glob_pattern(self):
        home = os.path.expanduser("~/.claude/*")
        self.assertEqual(run({"tool_name": "Glob", "tool_input": {"pattern": home}, "cwd": self.d}), 2)
        self.assertEqual(run({"tool_name": "Glob", "tool_input": {"pattern": "**/*.md"}, "cwd": self.d}), 0)

    def test_link_out(self):
        os.symlink("/etc", os.path.join(self.d, "l"))
        self.assertEqual(self.code("Write", "l/x"), 2)


class FailClosed(unittest.TestCase):
    def test_bad_input(self):
        self.assertEqual(run(None, raw="not json"), 2)
        self.assertEqual(run(None, raw="[1]"), 2)

    def test_missing_script_blocks(self):
        p = subprocess.run([sys.executable, "-I", "/nonexistent/box-guard.py"], input="{}",
                           capture_output=True, text=True)
        self.assertEqual(p.returncode, 2)

    def test_managed_settings(self):
        with open(os.path.join(HERE, "managed-settings.json")) as f:
            d = json.load(f)
        self.assertIs(d["allowManagedHooksOnly"], True)
        h = d["hooks"]["PreToolUse"][0]
        for t in ("Bash", "Read", "Write", "Edit", "Glob", "Grep"):
            self.assertIn(t, h["matcher"].split("|"))
        self.assertEqual(h["hooks"][0]["command"],
                         "/usr/bin/python3 -I /usr/local/lib/box-guard/box-guard.py")
        self.assertEqual(h["hooks"][0]["onFailure"], "block")
        # a leading wildcard in a Bash deny rule would also deny commit messages and greps that
        # name the word ("git commit -m 'remove git push step'"); the guard covers chained calls
        for rule in d["permissions"]["deny"]:
            self.assertFalse(rule.startswith("Bash(*"), rule)
        self.assertIn("Bash(git push:*)", d["permissions"]["deny"])
        self.assertIn("Bash(gh:*)", d["permissions"]["deny"])


if __name__ == "__main__":
    unittest.main()
