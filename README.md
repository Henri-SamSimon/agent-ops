# Agent Ops: guardrails for a one-person AI agent system

I run a small system of AI agents (Claude Code sessions, a Grok bot, a mailbox worker on a server) that build and change their own code. This repo shows the **six parts that keep it safe and honest**. Each one exists because something went wrong without it.

| Part | What it does | Why it exists |
|---|---|---|
| [`xreview/`](xreview/) (the analyzer) | Critic first: a fresh Claude agent with no history reviews every change. A second model family (Grok) reviews only after a critic PASS, only for an important list (high risk, security, safety rules, money, messages to other people, deletion, deploys), and mostly at night. PASS-FIX-STOP verdicts, a review budget per job (rounds and dollars), a round judge, a usage-pool brake, and a nightly re-check of daytime passes. | The agent that writes the code must never grade it, and review must not eat the budget. |
| [`mergegate/`](mergegate/) | The only way to merge. It fails closed: every test suite must pass on the exact commit, in a sandboxed fresh clone, the analyzer must agree (a high-risk or important PR that ended with the critic alone is refused), and GitHub must still see the same head. | On 4 Nov 2026 a PR was merged although one test suite had failed on that very commit. |
| [`mailbox-worker/`](mailbox-worker/) | Two agents that can't reach each other talk through a git repo: tasks in `inbox/`, replies in `outbox/`. A headless Claude Code worker answers them. It quarantines files it doesn't own, aborts half-done rebases, waits out usage limits, and restarts itself when a prompt never starts. | It jammed twice in one week: a rebase conflict with another writer (21–23 Nov), and a surprise Claude Code dialog that swallowed the night's task (24 Nov). |
| [`guard/`](guard/) | A pre-command hook for the coding agent: blocks raw merges, chained commands after the merge gate, pushes to `main`, `rm`, and `sudo` over the build user. | A text rule in a prompt is a suggestion; a hook is a wall. |
| [`install/`](install/) | Installs a Docker Compose project on the server from a merged commit: drift check, staged files, pre-switch checks, a backup, its own image tag per run, a live check, and an automatic rollback with a second live check. Only two hard-coded projects; no volume deletes, no `rm`, no `sudo`. | Agents may deploy without asking first only if every step has a tested way back. |
| [`homelab/`](homelab/) | Headless worker agents on a second machine: plain ssh without forwarding, root-owned settings with a guard hook and a deny list (no `git push`, no `gh`), no GitHub token on the machine. The main machine pushes the base in and fetches the branch back; private-data repos are refused or run without their history. | More agents at once, without handing a second machine the keys to GitHub or the server. |

## My role

I designed the system and its rules: what each part must check, when it must refuse, and what happens after an incident. AI agents (Claude Code, under exactly these guardrails) wrote most of the code; every change went through the analyzer and the merge gate shown here before it went live. The `xreview` README and the incident notes are the trail of that work.

## How a change goes from idea to live

```mermaid
flowchart LR
  A[Idea or brief] --> B[Plan + test]
  B --> C[Build on a branch]
  C --> D{Critic: fresh Claude agent}
  D -- FIX --> C
  D -- PASS, important list --> K{Second model, mostly at night}
  K -- FIX --> C
  D -- limit or budget reached --> J{Round judge}
  K -- limit or budget reached --> J
  J -- one more round --> C
  J -- redesign once --> R[Simpler design]
  J -- park --> P[Parked: on the results page]
  D -- PASS, other work --> E{Merge gate}
  K -- PASS --> E
  E -- refused --> C
  E -- merged --> F[Deploy with backup + written rollback]
  F --> G{Live check}
  G -- fails --> H[Roll back, report]
  G -- passes --> I[Record: deploy log + wiki]
```

Five rules shape all of it:
1. **The one who builds never grades.** Every change first goes to a fresh critic agent with no session history, and the merge gate is loaded from `main`, never from the PR it merges, so a PR can't weaken its own gate.
2. **The expensive reviewer only where it matters.** The second model family checks only the important list, after a critic PASS, and by default at night on the cheaper model. By day it runs only when the manager marks the work urgent with a one-line reason: one pass, at most 4 a day for the whole system.
3. **Fail closed.** A missing reading, an unreadable log, a test that can't run: all count as "no".
4. **Loops stop by budget, not by a human.** Each review job has a budget (12 model rounds and $15 of logged cost per label). Past a round limit or at the end of the budget, a fresh judge agent decides: one more round (small, local problems), one redesign (the same structural flaw keeps coming back), or park the job.
5. **Lean review** (the working rule since 3 Dec 2026; the code follows step by step). One full review per change. Only serious findings block a merge: a security hole, data loss, money, a message to another person, a broken rollback, failing tests, or a change that doesn't do what the brief asked. Everything else goes on a follow-up list in the PR and gets fixed in a later change. After a fix, the next round checks the fix and the changed lines.

## What's real here

This is code from a running system, lightly cleaned for publication (server names, paths and personal notes removed). The mailbox worker also served a news-digest agent, which isn't published; its settings are still mentioned in `mailbox-worker/MAILBOX.md`. Dates and incidents in the READMEs are real. Some READMEs mention files from the private repo (`raw/…`, `wiki/…`, `schema/…`): that's the system's memory layout, which isn't published.

## Running the tests

Everything runs offline, with no API keys:

```bash
cd mergegate && python3 -m unittest discover -s tests
cd xreview && python3 -m unittest discover -s tests
cd mailbox-worker && bash tests/test-watcher.sh && bash tests/test-commit-scope.sh
cd install && python3 -m unittest discover -s tests
cd homelab && python3 -I test_box_guard.py && bash test_box_run_worker.sh && bash test_box_job.sh
```

A few analyzer tests need private modules (the content check, one daybrief file) and skip themselves in this copy.

Python 3.11+, bash, git. The merge gate's sandbox profile (`tests-sandbox.sb`) is macOS `sandbox-exec`.

## Built with

Claude Code (Opus and Sonnet) as builder, critic and round judge, Grok 4.7 via the Cursor CLI as the second-model reviewer, Herdr to drive a headless Claude Code session, Docker for the mailbox worker. Most of the code was written by agents under these guardrails; the design decisions and the rules are mine.
