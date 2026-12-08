#!/bin/bash
# Start one headless Claude worker on the worker box (trusted form, 3 Dec 2026). The brief comes on stdin.
# Usage (from the Mac):
#   ssh -a -x -o ClearAllForwardings=yes you@worker-box box-run-worker [--repo <id>] [--model sonnet|opus|haiku|fable] <name> < brief.txt > <scratchpad>/<name>.out 2>&1
# Works in ~/<repo>/wt-<name>, a git worktree the manager made. The worker commits on its branch;
# it never pushes and never uses gh (the manager pushes the branch and opens the PR from the Mac).
# Web tools are allowed (the owner's yes, 3 Dec ~00:05). The guard hook and the deny rules come from the
# root-owned managed settings (/etc/claude-code/managed-settings.json).
set -eu
repo="ops-repo"; model="sonnet"
while [ $# -gt 1 ]; do
  case "$1" in
    --repo) repo="$2"; shift 2;;
    --model) model="$2"; shift 2;;
    *) echo "bad argument"; exit 2;;
  esac
done
name="${1:-}"
case "$name" in (*[!a-z0-9-]*|""|-*) echo "bad name"; exit 2;; esac
# repo = the folder name under ~ on the worker box: lower case, digits, "-"; at most 40 characters.
case "$repo" in (*[!a-z0-9-]*|""|-*) echo "bad repo"; exit 2;; esac
[ "${#repo}" -le 40 ] || { echo "bad repo"; exit 2; }
# The old Notes repo never runs here. notes-v2 runs only in box_job.sh's private mode (its worker box
# repo holds one parentless commit without the excluded paths of box-private-repos.txt; cockpit, 3 Dec).
case "$repo" in notes) echo "refused: Notes repo"; exit 2;; esac
# Without --model the CLI default ran (Fable 5.2 in the worker box test "automode-test", 3 Dec).
# The aliases opus, haiku and fable are unverified on the worker box until the verifier (step 8).
case "$model" in (sonnet|opus|haiku|fable) ;; (*) echo "bad model"; exit 2;; esac
dir="$HOME/$repo/wt-$name"
[ -d "$dir" ] && [ ! -L "$dir" ] || { echo "no folder $dir"; exit 2; }
cd "$dir"
CLAUDE_CODE_OAUTH_TOKEN="$(python3 -I -c 'import json,os;print(json.load(open(os.path.expanduser("~/.claude/settings.json")))["env"]["CLAUDE_CODE_OAUTH_TOKEN"])')"
export CLAUDE_CODE_OAUTH_TOKEN
exec "$HOME/.local/bin/claude" -p --model "$model" --permission-mode acceptEdits --max-turns 60 \
  --allowedTools "Bash(git add:*)" "Bash(git commit:*)" "Bash(git status:*)" "Bash(git diff:*)" \
  "Bash(git log:*)" "Bash(git show:*)" "Bash(ls:*)" "Bash(cat:*)" "Bash(grep:*)" "Bash(python3:*)" \
  Read Write Edit Glob Grep WebSearch WebFetch
