#!/bin/bash
# box_job.sh: one remote worker job for any git repo on the Mac. Trusted form M (the owner, 3 Dec 2026:
# "trusted machine, yes"; cockpit: M = no GitHub token on the worker box). Design: README.md.
#
#   box_job.sh <repo path> <job name> <brief file> [--model sonnet|opus|haiku|fable] [--scratch <dir>]
#
# 1. base = origin's default branch after a fetch (a repo without origin: its current HEAD)
# 2. push the base to the worker box as base-<job> (bare repo ~/<id>/repo.git, made on first use;
#    id = folder name); no ref is written into the Mac repo except box/<job> (private mode:
#    also refs/box-raw/<job>, kept only on a refusal; plus the stripped and rebuilt commits)
# 3. preflight, worktree ~/<id>/wt-<job> on branch <job>, the worker (box-run-worker)
# 4. fetch only refs/heads/<job> into the Mac branch box/<job>: no tags, no submodules, no hooks,
#    objects checked (fsck); refused unless it starts from the base, has commits, and leaves
#    .github/ alone (a pushed workflow would run on GitHub)
# 5. GitHub origin without workflows: push box/<job> and open a draft PR to the default branch.
#    Else stop at "branch fetched". The critic and the merge gate run on the Mac as for any PR.
# Nothing from the worker box runs on the Mac. Repos with tracked private folders are refused,
# except a repo in the private list (box-private-repos.txt): "private mode" sends one parentless
# commit of the base tree minus the excluded paths (no history), refuses any worker commit that
# touches an excluded path, and rebuilds the worker's commits on the real base as box/<job>.
# Run it as a background Bash job (the worker takes minutes). Exit: 0 ok, 2 refused or bad
# argument, 3 a step failed (log in the scratch folder), 4 the worker failed and left no commits.
set -euo pipefail
export GIT_SSH_COMMAND="ssh -a -x -o ClearAllForwardings=yes -o ForwardAgent=no -o ForwardX11=no"
# Tests replace these two (a local folder instead of the worker box); the real run never sets them.
URL="${BOX_URL_PREFIX:-you@worker-box:}"
read -r -a SSH <<<"${BOX_SSH_CMD:-ssh -a -x -o ClearAllForwardings=yes you@worker-box}"
# no Windows: no WSL binfmt entry, every interop socket root-only, and no Windows drive mounted
# (/mnt/<letter>, any drvfs mount, any /mnt/.../Windows; wsl.conf [automount] enabled=false)
PREFLIGHT='! ls /proc/sys/fs/binfmt_misc | grep -qi wsl && test -z "$(find /run/WSL -name "*_interop" ! -user root -o -name "*_interop" -writable)" && ! grep -qE "^[^ ]+ /mnt/([a-z]|[^ ]*/Windows) |^[^ ]+ [^ ]+ drvfs |aname=drvfs|path=[A-Za-z]:" /proc/mounts'
SAFE=(-c core.hooksPath=/dev/null -c core.fsmonitor=false -c fetch.fsckObjects=true -c transfer.fsckObjects=true)
die() { echo "$2"; exit "$1"; }
HERE="$(cd "$(dirname "$0")" && pwd -P)"
PRIV_LIST="${BOX_PRIVATE_LIST:-$HERE/box-private-repos.txt}"   # tests use their own list
ID=(-c user.name=box-job -c user.email=box-job@localhost)
step() { local log="$1"; shift; "$@" >> "$log" 2>&1 || die 3 "failed: $1 $2 (log $log)"; }

[ $# -ge 3 ] || die 2 "usage: box_job.sh <repo path> <job name> <brief file> [--model m] [--scratch dir]"
repo_in="$1"; job="$2"; brief="$3"; shift 3
model="sonnet"; s=""
while [ $# -gt 0 ]; do
  case "$1" in
    --model) model="${2:-}"; shift 2 || die 2 "bad --model";;
    --scratch) s="${2:-}"; shift 2 || die 2 "bad --scratch";;
    *) die 2 "bad argument $1";;
  esac
done
case "$model" in sonnet|opus|haiku|fable) ;; *) die 2 "bad model";; esac
[[ $job =~ ^[a-z0-9][a-z0-9-]{0,39}$ ]] || die 2 "bad job name (a-z, 0-9, -)"
case "$job" in main|master|head|base-*) die 2 "bad job name";; esac
[ -f "$brief" ] || die 2 "no brief file"
repo="$(git -C "$repo_in" rev-parse --show-toplevel 2>/dev/null)" || die 2 "not a git checkout: $repo_in"
repo="$(cd "$repo" && pwd -P)"
id="$(basename "$repo" | tr 'A-Z_.' 'a-z--' | tr -cd 'a-z0-9-')"; id="${id#-}"
[[ $id =~ ^[a-z0-9][a-z0-9-]{0,39}$ ]] || die 2 "cannot make an id from the folder name"
# Notes: the old repo is always refused; notes-v2 only in private mode (box-private-repos.txt).
origin="$(git -C "$repo" config --get remote.origin.url 2>/dev/null || true)"
common="$(cd "$(git -C "$repo" rev-parse --path-format=absolute --git-common-dir)" && pwd -P)"
# private mode: the main checkout (the folder that holds the common .git) is in the private list
main_dir="$(dirname "$common")"
excl=(); prc=0
lst="$(python3 -I "$HERE/box_private.py" list "$PRIV_LIST" "$main_dir" 2>&1)" || prc=$?
case "$prc" in
  0) while IFS= read -r e; do excl+=("$e"); done <<<"$lst";;
  1) ;;
  *) die 2 "refused: bad private list ($lst)";;
esac
# the old Notes repo stays refused, listed or not
case "$repo" in "$HOME/notes"|"$HOME/notes/"*) die 2 "refused: Notes repo";; esac
case "$common" in "$HOME/notes"|"$HOME/notes/"*) die 2 "refused: Notes repo";; esac
if [ ${#excl[@]} = 0 ]; then
  case "$repo" in "$HOME/notes-v2"|"$HOME/notes-v2/"*) die 2 "refused: Notes repo";; esac
  case "$id" in notes|notes-v2) die 2 "refused: Notes repo";; esac
  shopt -s nocasematch
  case "$origin" in *notes*) die 2 "refused: Notes repo";; esac
  shopt -u nocasematch
  case "$common" in "$HOME/notes-v2"|"$HOME/notes-v2/"*) die 2 "refused: Notes repo";; esac
fi
# agent-ops is the public showcase: each push needs the owner's OK, so no worker box job pushes there.
case "$repo" in "$HOME/agent-ops"|"$HOME/agent-ops/"*) die 2 "refused: agent-ops (public)";; esac
case "$id" in agent-ops) die 2 "refused: agent-ops (public)";; esac
shopt -s nocasematch
case "$origin" in *agent-ops*) die 2 "refused: agent-ops (public)";; esac
shopt -u nocasematch
[ -n "$s" ] || s="${TMPDIR:-/tmp}/box-$id-$job"
mkdir -p "$s"; log="$s/job.log"; echo "== $(date '+%F %T') job $job" >> "$log"   # append: a refused rerun keeps the old log
br="box/$job"
git -C "$repo" rev-parse -q --verify "refs/heads/$br" >/dev/null && die 2 "refused: branch $br exists on the Mac"
raw="refs/box-raw/$job"   # private mode: the worker's branch as fetched (never pushed anywhere)
git -C "$repo" rev-parse -q --verify "$raw" >/dev/null && die 2 "refused: $raw exists on the Mac"

# 1. base
if [ -n "$origin" ]; then
  # parallel jobs on one repo can race on the remote-tracking refs: retry a few times
  for i in 1 2 3; do
    git -C "$repo" "${SAFE[@]}" fetch -q origin >> "$log" 2>&1 && break
    [ "$i" = 3 ] && die 3 "failed: git fetch origin (log $log)"
    sleep 2
  done
  dflt="$(git -C "$repo" symbolic-ref -q --short refs/remotes/origin/HEAD 2>/dev/null || echo origin/main)"
  base="$(git -C "$repo" rev-parse --verify "$dflt^{commit}")" || die 3 "no $dflt"
  target="${dflt#origin/}"
else
  base="$(git -C "$repo" rev-parse --verify "HEAD^{commit}")" || die 3 "no HEAD"
  target=""
fi
# 1b. private mode: one parentless commit of the base tree minus the excluded paths (no history)
send="$base"
if [ ${#excl[@]} -gt 0 ]; then
  idx="$s/private-$$.index"; rm -f "$idx"
  GIT_INDEX_FILE="$idx" git -C "$repo" read-tree "$base"
  git -C "$repo" ls-tree -r -z --full-tree "$base" | python3 -I "$HERE/box_private.py" paths "${excl[@]}" > "$s/private-$$.drop"
  [ -s "$s/private-$$.drop" ] && GIT_INDEX_FILE="$idx" git -C "$repo" update-index -z --force-remove --stdin < "$s/private-$$.drop"
  ptree="$(GIT_INDEX_FILE="$idx" git -C "$repo" write-tree)"; rm -f "$idx" "$s/private-$$.drop"
  send="$(git -C "$repo" "${ID[@]}" commit-tree "$ptree" -m "worker box base for $job (private mode: no history, excluded paths removed)")"
  if git -C "$repo" ls-tree -r -z --name-only --full-tree "$send" | python3 -I "$HERE/box_private.py" hit "${excl[@]}" >> "$log"; then :; else
    die 3 "failed: the private base still holds an excluded path"
  fi
  echo "private mode: sending ${send:0:12} (tree of ${base:0:12} minus ${#excl[@]} excluded paths, no history)"
fi
# 2a. the wall check first, so a failed check leaves the worker box unchanged
step "$log" "${SSH[@]}" "$PREFLIGHT"
# 2. send. The worker box repo remembers which Mac repo it belongs to (a hash of the origin URL, or of
# the Mac path without origin), so two Mac repos with the same folder name never share it. A job
# name already used on the worker box is refused before anything changes there.
key="$(printf '%s' "${origin:-path:$repo}" | shasum -a 256 | cut -c1-64)"
rc=0
# first use: made under a job-own name, then renamed in one step (os.rename refuses a non-empty
# target), so 4 parallel first jobs on a new repo never see a half-made repo
"${SSH[@]}" "test -d $id/repo.git || { mkdir -p $id && git init -q --bare $id/repo.git.new-$job \
&& echo $key > $id/repo.git.new-$job/description && { python3 -I -c 'import os,sys; os.rename(sys.argv[1], sys.argv[2])' \
$id/repo.git.new-$job $id/repo.git 2>/dev/null || rm -rf $id/repo.git.new-$job; }; }; \
test \"\$(cat $id/repo.git/description)\" = $key || exit 41; \
git -C $id/repo.git rev-parse -q --verify refs/heads/$job >/dev/null && exit 42; \
git -C $id/repo.git rev-parse -q --verify refs/heads/base-$job >/dev/null && exit 42; \
test -e $id/wt-$job && exit 42; exit 0" >> "$log" 2>&1 || rc=$?
case "$rc" in
  0) ;;
  41) die 2 "refused: the worker box repo $id belongs to another Mac repo (same folder name)";;
  42) die 2 "refused: job name $job was used on the worker box before (one-use names)";;
  *) die 3 "failed: worker box repo check (exit $rc, log $log)";;
esac
# one base ref per job on the worker box, so two jobs on one repo never share a moving base
step "$log" git -C "$repo" push -q "$URL$id/repo.git" "$send:refs/heads/base-$job"
# 3. worker
step "$log" "${SSH[@]}" "git -C $id/repo.git worktree add -q ../wt-$job -b $job $send"
wcode=0
"${SSH[@]}" box-run-worker --repo "$id" --model "$model" "$job" < "$brief" > "$s/worker.out" 2>&1 || wcode=$?
echo "worker exit $wcode (output $s/worker.out)"
# 4. fetch back: only this branch, into box/<job> (private mode: into refs/box-raw/<job>)
got="refs/heads/$br"; [ ${#excl[@]} -gt 0 ] && got="$raw"
step "$log" git -C "$repo" "${SAFE[@]}" fetch -q --no-tags --no-recurse-submodules --no-write-fetch-head \
  "$URL$id/repo.git" "refs/heads/$job:$got"
git -C "$repo" merge-base --is-ancestor "$send" "$got" || die 2 "refused: $got does not start from the base (kept on the Mac for a look)"
n="$(git -C "$repo" rev-list --count "$send..$got")"
if [ "$n" = 0 ]; then
  git -C "$repo" update-ref -d "$got" 2>/dev/null || true   # an empty ref only: it holds no work
  [ "$wcode" = 0 ] && die 2 "refused: the worker made no commits" || die 4 "the worker failed and made no commits"
fi
if [ ${#excl[@]} -gt 0 ]; then
  # 4b. private mode: refuse merges and any commit that touches an excluded path; then rebuild
  # each worker commit on the real base: its tree plus the excluded entries of the real base
  [ "$(git -C "$repo" rev-list --count --merges "$send..$got")" = 0 ] || die 2 "refused: $got has merge commits (kept as $raw)"
  if git -C "$repo" -c core.quotePath=false log -z --format= --name-only --no-renames "$send..$got" \
       | python3 -I "$HERE/box_private.py" hit "${excl[@]}" > "$s/private-hit.txt"; then :; else
    die 2 "refused: a worker commit touches an excluded path ($(head -c 200 "$s/private-hit.txt")); kept as $raw"
  fi
  git -C "$repo" ls-tree -r -z --full-tree "$base" | python3 -I "$HERE/box_private.py" pick "${excl[@]}" > "$s/private-keep"
  prev="$base"
  for c in $(git -C "$repo" rev-list --reverse "$send..$got"); do
    idx="$s/private-$$.index"; rm -f "$idx"
    GIT_INDEX_FILE="$idx" git -C "$repo" read-tree "$c"
    if [ -s "$s/private-keep" ]; then
      GIT_INDEX_FILE="$idx" git -C "$repo" update-index -z --index-info < "$s/private-keep" >> "$log" 2>&1 \
        || die 2 "refused: $got cannot be rebuilt on the real base (kept as $raw)"
    fi
    t="$(GIT_INDEX_FILE="$idx" git -C "$repo" write-tree 2>> "$log")" \
      || die 2 "refused: $got cannot be rebuilt on the real base (kept as $raw)"
    rm -f "$idx"
    git -C "$repo" log -1 --format=%B "$c" > "$s/private-msg"
    prev="$(GIT_AUTHOR_NAME="$(git -C "$repo" log -1 --format=%an "$c")" \
            GIT_AUTHOR_EMAIL="$(git -C "$repo" log -1 --format=%ae "$c")" \
            GIT_AUTHOR_DATE="$(git -C "$repo" log -1 --format=%aI "$c")" \
            git -C "$repo" "${ID[@]}" commit-tree "$t" -p "$prev" -F "$s/private-msg")"
  done
  rm -f "$s/private-keep" "$s/private-msg"
  a="$(git -C "$repo" diff --binary --full-index "$send" "$got" | shasum -a 256)"
  b="$(git -C "$repo" diff --binary --full-index "$base" "$prev" | shasum -a 256)"
  [ "$a" = "$b" ] || die 3 "failed: the rebuilt branch differs from the worker's diff (kept as $raw)"
  git -C "$repo" update-ref "refs/heads/$br" "$prev" 0000000000000000000000000000000000000000 \
    || die 3 "failed: cannot make $br"
  git -C "$repo" update-ref -d "$raw"
  echo "private mode: $n worker commits rebuilt on ${base:0:12} as $br (same diff)"
fi
# a pathspec, no pipeline: name quoting does not matter, and no SIGPIPE can fail it open
if [ -n "$(git -C "$repo" diff --name-only "$base" "$br" -- ':(icase).github')" ]; then
  die 2 "refused: $br changes .github/ (a workflow would run on GitHub); kept on the Mac for a look"
fi
files="$(git -C "$repo" diff --name-only "$base" "$br" | wc -l | tr -d ' ')"
echo "fetched: $br ($n commits, $files files) from base ${base:0:12}"
# 5. GitHub
case "$origin" in
  https://github.com/*|git"@github.com:"*) ;;
  *) echo "no GitHub origin: done at branch $br"; exit 0;;
esac
# A push of box/<job> would start the repo's workflows on the worker's code (with repo secrets
# and GITHUB_TOKEN) before the critic: a repo with workflows stops here; the manager pushes after
# the critic PASS.
# A public (or unknown) repo stops here too: a push there publishes worker box work without the owner's OK.
vis="$(cd "$repo" && gh repo view "$origin" --json visibility -q .visibility 2>/dev/null || true)"   # the push target, not gh's default remote
if [ "$vis" != PRIVATE ]; then
  echo "the repo is not known to be private ($vis): done at branch $br (push only after the critic PASS and the owner's OK)"; exit 0
fi
if [ -n "$(git -C "$repo" ls-tree -r --name-only "$base" -- .github/workflows)" ]; then
  echo "the repo has GitHub workflows: done at branch $br (push it only after the critic PASS)"; exit 0
fi
step "$log" git -C "$repo" push -q origin "refs/heads/$br:refs/heads/$br"
( cd "$repo" && gh pr create --draft --base "$target" --head "$br" --title "remote worker: $job" \
    --body "Made by a remote worker (trusted form M, model $model, worker exit $wcode). Branch from base ${base:0:12}: $n commits, $files files. Not reviewed yet: critic, then the merge gate." ) \
    > "$s/pr.log" 2>&1 || die 3 "failed: gh pr create (log $s/pr.log)"
echo "draft PR: $(tail -1 "$s/pr.log")"
