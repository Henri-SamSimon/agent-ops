# mergegate: the only way to merge (the owner, 4 Nov 2026)

## Summary

A merge used to rest on judgment. On 4 Nov a PR was merged although one test suite had failed on
that very commit (incident (in the private ops repo)). `safe_merge.py` turns the rule into a check
that fails closed. It merges a PR only when:

- the checkout is clean (no changed or untracked files) and sits exactly on the PR's head commit;
- that commit contains the latest `main` as **GitHub** has it (read with `gh api` before the
  tests and again right before merging, so a test can't redirect a local fetch);
- **every** test suite (`<folder>/tests` and `<folder>/<sub>/tests`) passes on it in one run, in a
  **fresh clone of exactly that commit** (each suite in a clone and scratch folder of its own, so
  no suite can touch the files another suite runs) made from the main checkout's object store, **inside a
  macOS sandbox** (`tests-sandbox.sb`: no network at all, no writes outside the scratch folder,
  no reading of the gh login, ssh keys or keychains), so a test can't merge or tamper by itself;
  afterwards the clone must be unchanged (same commit, clean, no skip-worktree flags);
- `--risk` is not lower than the PR's own `Risk:` line;
- the second checker (`xreview/xreview.py gate`, called for **every** risk) allows it (`--redesign` is
  passed on to `gate`: `xreview/judge.md` and the `review --redesign` help), names the
  last stage it ran and, after any review, confirms it reviewed exactly this commit: `critic` (every PR first: a fresh Claude agent) or `strict` (Grok after a critic PASS, for the important list: HIGH, security, `important.paths`; the owner 25 Nov 2026; `schema/BUILD-STRATEGY.md` §6); a merge that ended with the critic is refused for HIGH, `--security` or `--important`; "none" only from an older gate, and then accepted only for LOW without `--security` or `--important`; `--important`: on the important list although no listed path changes, passed on to `gate`; `--urgent "<reason>"`: the manager's call, Grok for important work by day (one fast pass, at most 4 a day; the owner, 2 Dec 2026: "build all 4"), passed on to `gate`;
- for every HIGH and every security-relevant merge (and in thorough mode): a separate Claude
  review file names this commit and says `VERDICT: pass` or `VERDICT: concerns` (stricter than
  the owner's thorough-mode rule on purpose, so nothing depends on the checker's wording; the owner can
  loosen it);
- the head hasn't moved meanwhile.

Then it merges with `--match-head-commit <sha>`, so GitHub refuses too if anything changed.

**It always runs from the main checkout** (`<ops-repo>`, kept on `origin/main`) and never
from the PR's own copy: a PR could otherwise weaken the gate and merge itself through it (the one
doing the work never grades it). The script refuses to run from inside the repo it is merging, and
`.claude/settings.json` allows only the main checkout's path. A raw `gh pr merge` (and the
`gh api` merge route) is denied there, and the hook `.claude/hooks/guard_bash.py` blocks it also
when quoted or escaped (quotes, `$'..'`, backslashes are stripped first), plus anything chained
after `safe_merge.py` and sudo/su over `ssh builder`. Shell expansion or a script can still get
past a text check; the real boundary would be branch protection on `main` (the owner's decision). Any
command with gh and the word "merge" is blocked: write PR bodies with `--body-file`, split commands. Deny and hook are backstops; the script is the
gate. They also block any shell command that merely contains those words, which is intended.

**The second checker is main's too.** The script calls `xreview/xreview.py` from the checkout it
runs from, never from the PR, and refuses unless that checkout's `xreview/` is exactly
`origin/main` and the script itself equals `origin/main`'s copy. The only exception is the merge
that first brings `safe_merge.py` onto `main` (#104): it is logged as `bootstrap`.

**Known limit: the PR's tests run with this user's rights, inside the sandbox.** The sandbox takes
away the network and every write outside the scratch folder, so a test can't merge, push, or
change the main checkout or the git/gh config. It can still read most of this user's files
(not the gh login, ssh keys or keychains), but with no network it can't send them anywhere. The script re-checks
the clone, the PR checkout and main's tools (`xreview/`, itself) after the tests and again right
before merging; the second checker and the Claude review read the test code first. On the server, slice S4 does the same with bubblewrap.

**Accepted limit: a test written to lie can fake its own pass.** The runner runs each suite in a
child process and only the parent writes the gate's line with a secret nonce (via stdin), so a
test can't print that line or exit early as a pass. But code that runs inside the suite can
still report a false result through the child's report pipe. No runner can prevent that; the
defence is the review of the test code (second checker, Claude review for HIGH/security).
At night the checker is still called for LOW but answers "review tier none" (no review), so LOW
is only for changes a reader can fully check.

**Known limit:** the Claude review file proves that a review of this exact commit exists and what
it said, not who wrote it. Its sha256 goes into the merge log, and the coordinator keeps the
file; it is written from a separate review session, not by the session that merges.

```
python3 <ops-repo>/mergegate/safe_merge.py --pr 101 --risk LOW --repo ~/ops-repo/wt-x
python3 <ops-repo>/mergegate/safe_merge.py --pr 101 --risk HIGH --security \
    --claude-review /path/review-101.txt --repo ~/ops-repo/wt-x
```

Exit 0 = merged; 1 = refused (the reason is printed). Every attempt is one JSON line in
`~/ops/logs/merges.log` (time, PR, sha, risk, each suite's result, the second checker's
exit, the Claude review file). A flaky suite costs a rerun, never a bad merge. Tests:
`python3 -m unittest discover -s mergegate/tests`.

Why this shape: one small script, standard library only, the same suite discovery we used by hand
(now one level deeper, so `repairer/*/tests` run too); the risk level and the security flag are
passed through to `xreview/xreview.py gate`. Fixed after an independent Claude review of PR #104
(4 Nov): security-with-LOW bypass, missing thorough-mode Claude review, over-broad allow rule, PR
running its own gate copy. Fixed after the second checker's third thorough review (5 Nov): tests in a fresh
clone without the GitHub login, main read from GitHub, the `guard_bash.py` hook
(findings (in the private ops repo)).

**Settings** (`config.json`, autonomy C to change): `log_file`, `suite_timeout_s` (1800),
`gate_timeout_s` (6000 since 18 Nov, was 4200; longer than the checker's own wait `wait_s` 5400; the owner's yes: `raw/owner/2026-11-18/2026-11-18-grok-timeout-raise-owner.md`), `claude_review_for` (`HIGH`,
`security`, `thorough`: which merges need the separate Claude review file), `sandbox`
(`/usr/bin/sandbox-exec`). Missing or incomplete = every merge is refused. After the bootstrap,
the main checkout's whole `mergegate/` must equal `origin/main`, and neither `xreview/` nor
`mergegate/` may carry skip-worktree or assume-unchanged flags.
