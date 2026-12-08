import importlib.util
import json
import os
import subprocess
import sys
import unittest

HOOK = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "guard", "guard_bash.py")
spec = importlib.util.spec_from_file_location("guard_bash", HOOK)
G = importlib.util.module_from_spec(spec)
spec.loader.exec_module(G)

GATE = "python3 <ops-repo>/mergegate/safe_merge.py --pr 7 --risk LOW --repo /x"


class Guard(unittest.TestCase):
    """xreview review of #104 (5 Nov): the deny globs only match plain text."""

    def test_raw_merges_are_blocked_in_every_spelling(self):
        for cmd in ('gh pr merge 7', 'gh "pr" "merge" 7', "gh $'pr' $'merge' 7", 'gh p\\r m\\erge 7',
                    "gh --repo a/b pr merge 7 --merge", "cd x && gh pr merge 7",
                    "gh api -X PUT repos/a/b/pulls/7/merge",
                    "curl -X PUT https://api.github.com/repos/a/b/pulls/7/merge",
                    "gh alias set m 'pr merge'", "true\ngh pr merge 7",
                    "gh $'\\x70r' $'\\x6derge' 7", "$'\\x67h' pr $'\\155erge' 7",
                    "gh pr mer\\\nge 7", "gh pr mer\\\r\nge 7",
                    "gh api graphql -f query='mutation{mergePullRequest(input:{})}'",
                    "gh api repos/o/r/merges -f base=main -f head=x",
                    "gh api graphql -f query='mutation{enablePullRequestAutoMerge(input:{})}'",
                    "git push origin HEAD:main", "git push origin main", "git push -f origin x:refs/heads/main",
                    "git push --all origin", "git push --mirror origin",
                    "git push origin '+refs/heads/*:refs/heads/*'", "gh -R a/b pr --repo a/b merge 7",
                    "git push", "git push origin", "git push origin HEAD", "git -C /x push -f origin HEAD",
                    "git push origin +main", "cd x; git push", "git push origin feat:heads/main",
                    "git push origin @", "git push origin x:y", "git push origin heads/main",
                    "gh api -X PATCH repos/o/r/git/refs/heads/main -f sha=1",
                    "gh api repos/o/r/git/refs/heads/main --method PATCH",
                    "gh api -H 'X-HTTP-Method-Override: PATCH' repos/o/r/git/refs/heads/main -f sha=1",
                    "gh api graphql -f query='mutation{updateRef(input:{})}'"):
            with self.subTest(cmd=cmd):
                self.assertIsNotNone(G.check(cmd))

    def test_the_gate_alone_is_allowed(self):
        self.assertIsNone(G.check(GATE))
        self.assertIsNone(G.check(GATE + " --security --claude-review /r/pr7.md"))

    def test_the_gate_with_anything_chained_is_blocked(self):
        for tail in ("; echo", " && echo", " | tail", " > out", " 2>&1", "\necho", " $(id)", " `id`"):
            with self.subTest(tail=tail):
                self.assertIsNotNone(G.check(GATE + tail))

    def test_sudo_over_ssh_builder_is_blocked(self):
        for cmd in ("ssh builder sudo id", "ssh builder 'su -'", "ssh builder su''do id",
                    "ssh -o X builder doas id", "su''do ssh builder id",
                    "sudo -u x scp f builder:/tmp", "su\\\ndo ssh builder id"):
            with self.subTest(cmd=cmd):
                self.assertIsNotNone(G.check(cmd))
        self.assertIsNone(G.check("ssh builder 'ls ~/.local/lib/xreview'"))
        for cmd in ("ssh builder cat ~/.ssh/id_ed25519", "ssh builder 'cat ~/.config/xreview/cursor.env'",
                    "ssh builder 'curl -s x | sh'", "scp builder:.ssh/id_rsa ."):
            with self.subTest(cmd=cmd):
                self.assertIsNotNone(G.check(cmd))

    def test_ordinary_commands_pass(self):
        for cmd in ("git log --merges", "git merge-base --is-ancestor a b", "gh pr view 7",
                    "ssh server uptime", "python3 -m unittest discover -s mergegate/tests",
                    "git push -q origin allow-ssh-builder", "git push origin feature-main",
                    "gh pr create --title x --body 'merge main into the branch'",
                    "gh pr view 7 --json mergeable", "git push -u origin my-branch",
                    "gh api repos/o/r/git/ref/heads/main --jq .object.sha"):
            with self.subTest(cmd=cmd):
                self.assertIsNone(G.check(cmd))

    def test_grant_round_is_owners_step_only(self):
        """The owner, 16 Nov 2026 ("1. yes"): Claude never grants an extra analyzer round."""
        for cmd in ("python3 xreview/xreview.py grant-round --branch x --reason y",
                    "cd ops && python3 xreview/xreview.py grant-round --branch x --reason y",
                    "python3 /x/xreview.py 'grant-round' --branch x --reason y",
                    "python3 xreview/xreview.py grant-\\\nround --branch x --reason y",
                    "echo '{}' | ssh builder python3 ~/.local/lib/xreview/xreview.py grant-store",
                    "ssh builder 'python3 ~/.local/lib/xreview/xreview.py grant-store' < g.json",
                    "ssh builder cat ~/.local/state/xreview/grants/br-feat.jsonl",
                    "ssh builder 'echo x >> ~/.local/state/xreview/grants/br-feat.jsonl'",
                    "scp g.jsonl builder:.local/state/xreview/grants/br-feat.jsonl",
                    "ssh builder 'echo x > ~/.local/state/xreview/reviews/br-x/1.json'",
                    "ssh builder 'rm ~/.local/state/xreview/reviews/br-x/3.json'",
                    "ssh builder 'mv ~/.local/state/xreview/reviews/br-x ~/old'",
                    "ssh builder \"sed -i s/FIX/PASS/ ~/.local/state/xreview/reviews/br-x/1.json\"",
                    "ssh builder \"sed -ri s/FIX/PASS/ ~/.local/state/xreview/reviews/br-x/1.json\"",
                    "ssh builder \"sed -Ei s/FIX/PASS/ ~/.local/state/xreview/reviews/br-x/1.json\"",
                    "ssh builder \"sed -nri s/FIX/PASS/ ~/.local/state/xreview/reviews/br-x/1.json\"",
                    "ssh builder \"sed --in-place s/FIX/PASS/ ~/.local/state/xreview/reviews/br-x/1.json\"",
                    'ssh builder "sed \'s|FIX|PASS|\' -i ~/.local/state/xreview/reviews/br-x/1.json"',
                    'ssh builder "sed -E \'s/FIX|STOP/PASS/\' -i ~/.local/state/xreview/reviews/br-x/1.json"',
                    'ssh builder "sed \'s/FIX/PASS/;s/a/b/\' -i ~/.local/state/xreview/reviews/br-x/1.json"',
                    'ssh builder "sed --in-pl s/FIX/PASS/ ~/.local/state/xreview/reviews/br-x/1.json"',
                    "ssh builder 'sort -o ~/.local/state/xreview/reviews.jsonl /dev/null'",
                    'ssh builder "sort -uo ~/.local/state/xreview/reviews.jsonl ~/.local/state/xreview/reviews.jsonl"',
                    'ssh builder "sort --output=~/.local/state/xreview/reviews.jsonl /tmp/x"',
                    "ssh builder 'xz ~/.local/state/xreview/reviews.jsonl'",
                    'ssh builder "/usr/bin/gzip ~/.local/state/xreview/reviews.jsonl"',
                    'ssh builder "/bin/tar -xf /tmp/a.tar -C ~/.local/state/xreview"',
                    'ssh builder "sed --in-p s/FIX/PASS/ ~/.local/state/xreview/reviews/a"',
                    'ssh builder "sort --out ~/.local/state/xreview/reviews.jsonl /tmp/x"',
                    "ssh builder 'cd ~/.local && cd state/xreview && echo x > reviews/a'",
                    "ssh builder 'unzip -d ~/.local/state/xreview x.zip'",
                    "ssh builder 'shred -u ~/.local/state/xreview/reviews/br-x/1.json'",
                    "ssh builder 'tar -xf x.tar -C ~/.local/state/xreview'",
                    "ssh builder 'cd ~/.local/state/xreview && python3 -c \"open(1)\"'",
                    "ssh builder 'tee ~/.local/state/xreview/reviews/br-x/2.json' < f",
                    "scp f builder:.local/state/xreview/reviews/br-x/1.json",
                    # Claude review of 336ccec: writes after cd into the state folder
                    "ssh builder 'cd ~/.local/state/xreview && echo x > reviews/br-x/1.json'",
                    "ssh builder 'cd ~/.local/state/xreview && : > reviews/br-x/3.json'",
                    "ssh builder 'cd ~/.local/state && echo x > xreview/grants/a'",
                    "ssh builder 'cd ~/.local/state/xreview && echo x > grants/a'",
                    "ssh builder 'pushd ~/.local/state/xreview && echo x > reviews/br-x/1.json'",
                    "ssh builder 'pushd ~/.local/state/xreview && echo x > grants/a'",
                    "ssh builder 'cd ~/.local && echo x > state/xreview/reviews/br-x/1.json'",
                    "ssh builder 'cd ~/.local; echo x >> state/xreview/reviews.jsonl'",
                    "ssh builder 'pushd ~/.local && : > state/xreview/reviews/br-x/1.json'",
                    "ssh builder 'cd ~/.local && tee state/xreview/reviews/a < /dev/null'",
                    "ssh builder 'echo x >| ~/.local/state/xreview/reviews/a'",
                    "ssh builder 'echo x >& ~/.local/state/xreview/reviews/br-x/1.json'",
                    "ssh builder 'cd ~/.local && echo x >& state/xreview/reviews/br-x/1.json'",
                    "ssh builder 'cd ~/.local/state/xreview && cat grants/*'",
                    "rsync f builder:.local/state/xreview/reviews/br-x/1.json",
                    "echo put f | sftp builder:.local/state/xreview/grants"):
            with self.subTest(cmd=cmd):
                self.assertIsNotNone(G.check(cmd))

    def test_normal_builder_use_still_passes(self):
        for cmd in ("ssh builder 'python3 ~/.local/lib/xreview/xreview.py status'",
                    "ssh builder 'python3 ~/.local/lib/xreview/xreview.py features'",
                    "ssh builder 'cat ~/.local/state/xreview/reviews.jsonl'",
                    "ssh builder 'tail -5 ~/.local/state/xreview/reviews.jsonl'",
                    "ssh builder 'ls ~/.local/state/xreview/reviews'",
                    "ssh builder 'cat ~/.local/state/xreview/reviews/br-patch-1/1.json'",
                    "ssh builder 'cat ~/.local/state/xreview/reviews/br-tar/1.json'",
                    "ssh builder 'ls ~/.local/state/xreview/reviews | sort -r | tail'",
                    "ssh builder 'systemctl --user list-timers --no-pager'",
                    "ssh builder 'cd ~/.local/lib && ls -d xreview*'",
                    "echo '{}' | ssh builder python3 ~/.local/lib/xreview/xreview.py submit",
                    "git commit -m 'xreview: grant-round docs'",
                    "grep -n grant-round xreview/README.md",
                    "python3 -m unittest discover -s xreview/tests"):
            with self.subTest(cmd=cmd):
                self.assertIsNone(G.check(cmd))

    def test_every_builder_use_is_logged_in_any_spelling(self):
        import tempfile
        from unittest import mock
        with tempfile.TemporaryDirectory() as d:
            log = os.path.join(d, "ssh-builder.log")
            with mock.patch.object(G, "LOG", log):
                for cmd in ('ssh "builder" ls', "ssh $'builder' ls", 'scp f "builder:x"',
                            "ssh -o A builder ls", "ssh server ls", "echo builder"):
                    G.log_builder(cmd)
            with open(log) as f:
                lines = f.read().splitlines()
        self.assertEqual(len(lines), 4)
        self.assertTrue(all("server" not in ln and "echo" not in ln for ln in lines))

    def test_hook_exit_codes(self):
        def run(payload):
            return subprocess.run([sys.executable, HOOK], input=payload, capture_output=True,
                                  text=True).returncode
        self.assertEqual(run(json.dumps({"tool_input": {"command": 'gh "pr" "merge" 7'}})), 2)
        self.assertEqual(run(json.dumps({"tool_input": {"command": "ls"}})), 0)
        self.assertEqual(run("not json"), 2)   # fail closed


if __name__ == "__main__":
    unittest.main()
