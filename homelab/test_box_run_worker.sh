#!/bin/bash
# Tests for box-run-worker.sh argument handling (no claude call, no token). Run: bash test_box_run_worker.sh
set -u
HERE="$(cd "$(dirname "$0")" && pwd)"
T="$(mktemp -d)"
trap 'rm -rf "$T"' EXIT
mkdir -p "$T/ops-repo/wt-a" "$T/web-app/wt-b" "$T/newproj/wt-d"
sed 's#exec "$HOME/.local/bin/claude"#echo RUN#; s#^CLAUDE_CODE_OAUTH_TOKEN=.*#CLAUDE_CODE_OAUTH_TOKEN=x#' \
  "$HERE/box-run-worker.sh" > "$T/s.sh"
fails=0
check() {  # expected-exit expected-text args...
  want="$1"; text="$2"; shift 2
  out="$(HOME="$T" bash "$T/s.sh" "$@" </dev/null 2>&1)"; got=$?
  if [ "$got" = "$want" ] && printf '%s' "$out" | grep -q -- "$text"; then echo "ok   $*"
  else echo "FAIL $* (exit $got)"; fails=$((fails+1)); fi
}
check 0 "acceptEdits" a
check 0 "model sonnet" a
check 0 "max-turns 60" a
check 0 "WebFetch" a
check 0 "acceptEdits" --repo web-app b
check 0 "model opus" --repo newproj --model opus d
check 2 "no folder" --repo web-app a
check 2 "no folder" --repo other a
check 2 "bad repo" --repo Evil a
check 2 "Notes" --repo notes a
check 2 "no folder" --repo notes-v2 a
check 2 "bad repo" --repo ../x a
check 2 "bad repo" --repo -x a
check 2 "bad repo" --repo a1234567890123456789012345678901234567890 a
check 2 "bad model" --model gpt a
check 2 "bad model" --model "sonnet;id" a
check 2 "bad argument" --profile web a
check 2 "bad argument" --evil x a
check 2 "bad name" ../a
check 2 "bad name" --repo web-app
check 2 "bad name" -x
ln -s "$T/ops-repo/wt-a" "$T/ops-repo/wt-link"
check 2 "no folder" link
# the worker never gets push or gh in its tool list
out="$(HOME="$T" bash "$T/s.sh" a </dev/null 2>&1)"
if printf '%s' "$out" | grep -q -e 'git push' -e 'Bash(gh'; then echo "FAIL push or gh allowed"; fails=$((fails+1))
else echo "ok   no push, no gh in the tool list"; fi
exit $fails
