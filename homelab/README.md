# homelab: a second machine for headless worker agents

The manager session (the Claude Code session I talk to) runs on my main machine. When a job
needs several agents at once, the manager hands some of them to a second machine at home, the
**worker box**. A worker there gets a brief, works on its own git branch, and commits. It never
pushes, never opens a pull request, and never sees a GitHub token. Everything that reaches
GitHub, the server or other people stays on the main machine, behind the same critic and merge
gate as any other change.

## The design

- **The manager stays on the main machine.** It writes the brief, starts the job, reads the
  report and opens the pull request. Merges, deploys and second-model reviews run only there.
- **Workers run headless over plain ssh.** One worker = one `claude -p` run, started as
  `ssh -a -x -o ClearAllForwardings=yes you@worker-box box-run-worker <name> < brief.txt`:
  no agent forwarding, no X11, no port forwarding, so a worker can't reach back into the main
  machine's keys or sessions.
- **Workers go where there is room, cheapest first:** the main machine (at most 2 workers), then
  a server sandbox once one exists, then the worker box (at most 4). The shared usage pool of
  the model subscription is the real limit on how many run at once.
- **No GitHub token and no keys on the worker box.** The main machine pushes the base commit to
  a bare repo on the worker box, the worker commits on a fresh worktree, and the main machine
  fetches only that one branch back (no tags, no submodules, hooks off, objects checked). A
  branch that does not start from the base, has no commits, or touches `.github/` is refused.
- **Root-owned managed settings.** The worker box's Claude Code reads a root-owned
  `managed-settings.json`: a deny list (no `sudo`, `rm`, `ssh`, `curl`, `wget`, no `git push`,
  no `gh`, no reads of the token files, all app connectors off), no bypass mode, and
  `allowManagedHooksOnly`, so the only hook that runs is the guard below. The worker's user
  can't change these files.
- **Private data stays home.** A repo whose history holds private folders is refused. The one
  exception is *private mode*: the main machine sends a single parentless commit of the base
  tree minus the excluded paths (no history), refuses any worker commit that touches an
  excluded path, and rebuilds the worker's commits on the real base, checking that the diff is
  byte for byte the same. The public showcase repo (this one) is refused too: each push to it
  needs a human OK.

The guard and the deny list are seat belts against mistakes (a worker that drifts off its
brief), not a wall against a hostile worker: `python3` is a full shell, and a hook only sees the
tool call. The walls are what is *not* on the machine (no token, no keys, no secrets) and the
review on the main machine before anything merges.

## Files

| File | What it does |
|---|---|
| `box_job.sh` | One job, run on the main machine: base, push to the worker box, preflight, worker, fetch back, checks, then a draft PR (only for a private repo without GitHub workflows; otherwise it stops at the branch and the manager pushes after the critic PASS). |
| `box-run-worker.sh` | The root-owned start script on the worker box: checks the name, repo and model, then runs `claude -p` in `acceptEdits` mode with a short tool list and 60 turns. |
| `box-guard.py` | The PreToolUse hook: blocks root, network tools, `git push`/remotes/config, `gh`, nested shells, token and env reads, persistence, and writes outside the worker's folder. It fails closed. |
| `managed-settings.json` | The root-owned settings: deny list, no bypass mode, only managed hooks. |
| `box_private.py` | Path checks for private mode (which paths are excluded, does a commit touch one). |
| `box-private-repos.txt` | The private-mode list (here only an example). |

## Running the tests

Offline, no ssh, no model call (a local folder plays the worker box, a fake `gh` answers):

```bash
cd homelab
python3 -I test_box_guard.py
bash test_box_run_worker.sh
bash test_box_job.sh
```

The job test needs bash, git and Python 3.11+. Exit code 0 means every check passed.

## Architecture

```mermaid
flowchart LR
  subgraph mesh [Private Tailscale mesh, WireGuard]
    main[Main machine: the manager]
    box[Worker box: headless workers]
    mini[Mac mini, ordered: later the main worker machine]
  end
  server[Server: public entry, always-on services]
  main -- push base, fetch branch --> box
  main -- ssh, deploys --> server
```

- **Network.** The main machine and the worker box join one private Tailscale mesh network (built
  on WireGuard); the main machine reaches the worker box through it. The server is a
  separate public machine that the main machine reaches over ssh.
- **Roles.** The main machine runs the manager. The server is the public entry point and runs
  the always-on services. The worker box runs headless worker agents. A Mac mini (ordered)
  becomes the main worker machine later.
- **Root access.** Root has its own narrow entry point: it accepts one fixed command, from one
  machine, with one key. The root-only setup is a reviewed script the owner runs once by hand.
  No agent ever gets root.
- **Power.** The worker box should be on only when needed: started when the main machine and
  the server are full, stopped after 20 minutes without a worker. This is planned; today it
  runs all the time.
- **Runbooks.** Every change to the setup gets a verifier, a status line at the top of its
  runbook (for example `TRUSTED: ACTIVE`) and a review before it goes live. If the status line
  changes, no worker starts until someone checks why.

## What's left out

The concrete setup (addresses, names, keys, rules, the exact root steps) is not published.
