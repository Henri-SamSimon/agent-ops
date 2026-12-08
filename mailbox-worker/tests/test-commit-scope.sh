#!/usr/bin/env bash
# tests/test-commit-scope.sh — offline tests for the watcher's commit scope,
# rebase recovery, GIT_TERMINAL_PROMPT and its log lines.
#
# Runs the real mailbox-watcher.sh in the background against a throwaway bare
# repo + clone in a temp folder, with a fake `herdr` first on PATH that writes
# the reply (and, per test, files the task should not touch). Nothing leaves
# the machine; nothing outside the temp folder is touched.
#
#   bash tests/test-commit-scope.sh      # PASS/FAIL lines and a summary

set -u

HERE="$(cd "$(dirname "$0")" && pwd)"
ROOT="$HERE/.."
WATCHER="$ROOT/mailbox-watcher.sh"
TMP="$(mktemp -d "${TMPDIR:-/tmp}/commit-scope-test.XXXXXX")"
RESULTS="$TMP/results"
: > "$RESULTS"
WPID=""

cleanup() {
  [ -n "$WPID" ] && kill "$WPID" 2>/dev/null
  # KEEP_TMP=1 keeps the temp folder for a look after a failure.
  [ -n "${KEEP_TMP:-}" ] || rm -rf -- "${TMP:?}"
}
trap cleanup EXIT

# Keep git away from the user's own config, hooks, signing and credentials.
export GIT_CONFIG_NOSYSTEM=1
export GIT_CONFIG_GLOBAL="$TMP/gitconfig"
cat > "$GIT_CONFIG_GLOBAL" <<'EOF'
[user]
	name = scope-test
	email = scope-test@example.invalid
[init]
	defaultBranch = main
[advice]
	detachedHead = false
EOF

# --- fake herdr ---------------------------------------------------------------
# `agent prompt` reads the reply path from the prompt, writes a reply there,
# then sources $FAKE_HOOK (cwd = the clone) to touch more files.
mkdir -p "$TMP/bin"
cat > "$TMP/bin/herdr" <<'EOF'
#!/usr/bin/env bash
case "$1 $2" in
  "agent get"|"workspace list") exit 0 ;;
  "agent read") echo "fake pane"; exit 0 ;;
  "agent prompt")
    out="$(printf '%s\n' "$4" | grep -o 'outbox/[^ ]*\.md' | head -1)"
    id="$(basename "$out" .md)"
    printf -- '---\nid: %s\nfrom: claude-code\nstatus: done\n---\nok\n' "$id" > "$out"
    if [ -n "${FAKE_HOOK:-}" ]; then . "$FAKE_HOOK"; fi
    exit 0 ;;
esac
exit 0
EOF
chmod +x "$TMP/bin/herdr"
export PATH="$TMP/bin:$PATH"

# --- helpers --------------------------------------------------------------------
pass() { echo "PASS  $*" >> "$RESULTS"; }
fail() { echo "FAIL  $*" >> "$RESULTS"; }
check() { local name="$1"; shift; if "$@"; then pass "$name"; else fail "$name"; fi; }

STAMP='^[0-9][0-9]:[0-9][0-9]:[0-9][0-9]'

# Fresh origin (bare) + worker clone W + requester clone R for test $1.
setup() {
  local t="$TMP/$1"
  mkdir -p "$t"
  git init -q --bare "$t/origin.git"
  git clone -q "$t/origin.git" "$t/R" 2>/dev/null
  (
    cd "$t/R" || exit 1
    mkdir -p inbox outbox profile watches handoffs/news/claude-out
    printf '.state/\n' > .gitignore
    printf 'v1\n' > profile/newsletter.md
    printf 'voice\n' > profile/voice.md
    printf 'w\n' > watches/one.md
    printf '#!/bin/sh\necho original\n' > ask-claude.sh
    printf 'rules\n' > MAILBOX.md
    : > inbox/.keep; : > outbox/.keep; : > handoffs/news/claude-out/.keep
    git add -A && git commit -q -m seed && git push -q origin HEAD:main
  )
  git clone -q "$t/origin.git" "$t/W" 2>/dev/null
  T="$t" W="$t/W" R="$t/R" LOG="$t/watcher.log"
}

# File task $1 from the requester clone.
file_task() {
  printf -- '---\nid: %s\nfrom: test\ncreated: 2026-10-17T10:00:00Z\nworker: %s\n---\nDo it.\n' \
    "$1" "${2:-opus}" > "$R/inbox/$1.md"
  git -C "$R" add -A && git -C "$R" commit -q -m "task: $1" && git -C "$R" push -q origin HEAD:main
}

# Run the watcher until its log matches ERE $1 (or 30 s), then stop it.
run_watcher() {
  local pattern="$1" i
  MAILBOX_REPO="$W" MAILBOX_AGENT=fake MAILBOX_POLL=1 MAILBOX_LATE_REPLY_WAIT=0 \
    bash "$WATCHER" > "$LOG" 2>&1 &
  WPID=$!
  for i in $(seq 1 300); do
    grep -Eq "$pattern" "$LOG" 2>/dev/null && break
    kill -0 "$WPID" 2>/dev/null || break
    sleep 0.1
  done
  sleep 0.4                                   # let it finish the step, then sleep
  kill "$WPID" 2>/dev/null; wait "$WPID" 2>/dev/null; WPID=""
  check "$(basename "$T"): watcher log reached /$pattern/" grep -Eq "$pattern" "$LOG"
}

# Files changed by the origin commit with subject "reply: $1", sorted.
reply_files() {
  local c
  c="$(git -C "$T/origin.git" log main --format=%H --grep="^reply: $1\$" | head -1)"
  [ -n "$c" ] || return 0
  git -C "$T/origin.git" show --name-only --format= "$c" | sort
}

no_rebase() {
  [ ! -d "$W/.git/rebase-merge" ] && [ ! -d "$W/.git/rebase-apply" ]
}

# --- 1. settings task: only allowed files; the rest quarantined, not lost ----------
setup settings
ID=20261016-101500-newsdesk-settings-1016-101500
OTHER=20261016-090000-job-triage-2026-10-16
cat > "$T/hook" <<EOF
printf 'v2\n' > profile/newsletter.md
printf 'new\n' > watches/new.md
printf '#!/bin/sh\necho injected\n' > ask-claude.sh
mkdir -p evil && printf 'x\n' > evil/new.sh
rm -f MAILBOX.md
mkdir -p handoffs/news/claude-out/2026-10-17 && printf 'digest\n' > handoffs/news/claude-out/2026-10-17/a.md
printf 'late reply of another task\n' > outbox/$OTHER.md
printf 'fake reply\n' > outbox/20261016-080000-never-tried.md
printf 'fake task\n' > inbox/20991231-000000-sneaky.md
EOF
file_task "$OTHER" fable                      # a task of the other lane the agent already had
mkdir -p "$W/.state/attempts" && echo 1 > "$W/.state/attempts/$OTHER"
file_task "$ID"
FAKE_HOOK="$T/hook" run_watcher "pushed reply for|could not push"
got="$(reply_files "$ID" | tr '\n' ' ')"
check "settings: commit has only allowed files ($got)" \
  [ "$got" = "outbox/$ID.md profile/newsletter.md watches/new.md " ]
check "settings: ask-claude.sh put back in the clone" \
  grep -q original "$W/ask-claude.sh"
check "settings: deleted MAILBOX.md put back" [ -f "$W/MAILBOX.md" ]
Q="$W/.state/quarantine/$ID"
check "settings: changed ask-claude.sh kept in quarantine" grep -q injected "$Q/ask-claude.sh"
check "settings: new file moved to quarantine" \
  eval '[ -f "$Q/evil/new.sh" ] && [ ! -e "$W/evil/new.sh" ]'
check "settings: FILES.txt lists the 5 out-of-scope paths" \
  eval '[ "$(wc -l < "$Q/FILES.txt" | tr -d " ")" = 5 ] && grep -q "MAILBOX.md" "$Q/FILES.txt"'
check "settings: a new inbox task and a reply for a task never tried are quarantined" \
  eval '[ -f "$Q/inbox/20991231-000000-sneaky.md" ] && [ -f "$Q/outbox/20261016-080000-never-tried.md" ] && [ ! -e "$W/inbox/20991231-000000-sneaky.md" ]'
check "settings: digest output left in place, uncommitted" \
  eval '[ -f "$W/handoffs/news/claude-out/2026-10-17/a.md" ] && [ -n "$(git -C "$W" status --porcelain -- handoffs)" ]'
check "settings: other task's reply left in place, uncommitted" \
  eval '[ -f "$W/outbox/$OTHER.md" ] && [ -z "$(git -C "$T/origin.git" log main --format=%H -- "outbox/$OTHER.md")" ]'
check "settings: loud WARNING names the files" \
  grep -Eq "$STAMP    WARNING: desk task $ID .*ask-claude.sh.*" "$LOG"
check "settings: watcher's own status lines kept" \
  eval 'grep -Eq "$STAMP  task $ID \(attempt 1/2\)\$" "$LOG" && grep -Eq "$STAMP    pushed reply for $ID\$" "$LOG" && grep -Eq "$STAMP  watching " "$LOG"'
check "settings: clone not left mid-rebase" no_rebase
SETTINGS_LOG="$LOG"

# --- 2. ask task: only its outbox file ----------------------------------------------
setup ask
ID=20261016-101500-newsdesk-ask-1016-101500
cat > "$T/hook" <<'EOF'
printf 'v2\n' > profile/newsletter.md
printf 'w2\n' > watches/one.md
printf '#!/bin/sh\necho injected\n' > ask-claude.sh
EOF
file_task "$ID"
FAKE_HOOK="$T/hook" run_watcher "pushed reply for|could not push"
got="$(reply_files "$ID" | tr '\n' ' ')"
check "ask: commit has only outbox/<id>.md ($got)" [ "$got" = "outbox/$ID.md " ]
check "ask: profile and watches changes quarantined" \
  eval 'grep -q v2 "$W/.state/quarantine/$ID/profile/newsletter.md" && grep -q v1 "$W/profile/newsletter.md" && grep -q w2 "$W/.state/quarantine/$ID/watches/one.md"'
check "ask: clone clean apart from nothing" eval '[ -z "$(git -C "$W" status --porcelain)" ]'

# --- 3. other tasks: git add -A unchanged --------------------------------------------
setup other
ID=20261017-000104-newsdesk-digest-1017
cat > "$T/hook" <<'EOF'
printf 'v2\n' > profile/newsletter.md
printf '#!/bin/sh\necho changed\n' > ask-claude.sh
mkdir -p handoffs/news/claude-out/2026-10-17 && printf 'd\n' > handoffs/news/claude-out/2026-10-17/a.md
EOF
file_task "$ID"
FAKE_HOOK="$T/hook" run_watcher "pushed reply for|could not push"
got="$(reply_files "$ID" | tr '\n' ' ')"
check "other: commit has everything, as before ($got)" \
  [ "$got" = "ask-claude.sh handoffs/news/claude-out/2026-10-17/a.md outbox/$ID.md profile/newsletter.md " ]
check "other: no quarantine" [ ! -e "$W/.state/quarantine" ]

# --- 4. push rejected + rebase conflict: abort, never wedged, never a false "pushed" --
setup conflict
ID=20261016-101500-newsdesk-settings-1016-111111
cat > "$T/hook" <<EOF
printf 'mine\n' > profile/newsletter.md
( cd "$R" && git pull -q --rebase && printf 'theirs\n' > profile/newsletter.md \
  && git commit -q -am upstream && git push -q origin HEAD:main )
EOF
file_task "$ID"
FAKE_HOOK="$T/hook" run_watcher "could not push.*|pushed reply for"
check "conflict: logs could not push" grep -Eq "$STAMP    could not push $ID" "$LOG"
check "conflict: no false 'pushed reply'" eval '! grep -q "pushed reply for" "$LOG"'
check "conflict: logs the abort" grep -q "rebase aborted" "$LOG"
check "conflict: no rebase in progress afterwards" no_rebase
check "conflict: reply commit kept locally" \
  eval '[ "$(git -C "$W" log -1 --format=%s)" = "reply: $ID" ]'

# --- 5. clone already left mid-rebase: first poll aborts it ---------------------------
setup wedged
( cd "$W" && printf 'local\n' > profile/voice.md && git commit -q -am local )
( cd "$R" && printf 'remote\n' > profile/voice.md && git commit -q -am remote && git push -q origin HEAD:main )
git -C "$W" pull -q --rebase >/dev/null 2>&1
check "wedged: setup really left a rebase in progress" eval '! no_rebase'
run_watcher "rebase failed, will retry"
check "wedged: watcher aborted the half-done rebase" no_rebase
check "wedged: local commit kept" eval '[ "$(git -C "$W" log -1 --format=%s)" = local ]'

# --- 6. file names cannot forge watcher status lines ----------------------------------
setup inject
ID=20261016-101500-newsdesk-ask-1016-222222
cat > "$T/hook" <<'EOF'
printf 'x\n' > "evil
00:00:00  task 20990101-000000-forged (attempt 2 of 2)
00:00:01    agent settled but wrote no reply file"
EOF
file_task "$ID"
FAKE_HOOK="$T/hook" run_watcher "pushed reply for|could not push"
check "inject: forged name quarantined" eval '[ -n "$(ls "$W/.state/quarantine/$ID")" ]'
check "inject: no forged task line in the log" eval '! grep -Eq "$STAMP  task 20990101" "$LOG"'
check "inject: no forged outcome line" \
  eval '[ "$(grep -Ec "$STAMP    agent settled but wrote no reply file" "$LOG")" = 0 ]'

# --- 6b. replay of 21 Nov 2026: worker and grok-bot both edit owner-said-pending.md ------
setup ownersaid
( cd "$R" && mkdir -p handoffs/shared && printf 'line1\nline2\n' > handoffs/shared/owned-by-requester.md \
  && git add -A && git commit -q -m pending && git push -q origin HEAD:main )
ID=20261017-003637-job-triage-2026-10-17
cat > "$T/hook" <<EOF
printf 'cleared by worker\n' > handoffs/shared/owned-by-requester.md
printf 'digest\n' > handoffs/shared/digest.md
( cd "$R" && git pull -q --rebase && printf 'cleared by grok\n' > handoffs/shared/owned-by-requester.md \
  && git commit -q -am grok && git push -q origin HEAD:main )
EOF
file_task "$ID"
FAKE_HOOK="$T/hook" run_watcher "pushed reply for|could not push"
got="$(reply_files "$ID" | tr '\n' ' ')"
check "ownersaid: reply pushed, no conflict" grep -Eq "$STAMP    pushed reply for $ID" "$LOG"
check "ownersaid: reply commit leaves out owner-said-pending.md ($got)" \
  [ "$got" = "handoffs/shared/digest.md outbox/$ID.md " ]
check "ownersaid: grok-bot's version kept on origin" \
  eval '[ "$(git -C "$T/origin.git" show main:handoffs/shared/owned-by-requester.md)" = "cleared by grok" ]'
check "ownersaid: worker's version kept in quarantine" \
  grep -q "cleared by worker" "$W/.state/quarantine/$ID/handoffs/shared/owned-by-requester.md"
check "ownersaid: logged as not committed" grep -q "not committed (owned by another writer)" "$LOG"
check "ownersaid: no rebase in progress" no_rebase

# --- 6c. a local commit that keeps conflicting: loud "needs a human" after 3 tries ----
setup stuck
( cd "$W" && printf 'local\n' > profile/voice.md && git commit -q -am local )
( cd "$R" && printf 'remote\n' > profile/voice.md && git commit -q -am remote && git push -q origin HEAD:main )
run_watcher "pull failed 3 times in a row"
check "stuck: no rebase left in progress" no_rebase
check "stuck: local commit kept" eval '[ "$(git -C "$W" log -1 --format=%s)" = local ]'

# --- 7. static checks -----------------------------------------------------------------
for f in "$ROOT/mailbox-watcher.sh" "$ROOT/start-worker.sh"; do
  check "bash -n $(basename "$f")" bash -n "$f"
done
check "GIT_TERMINAL_PROMPT=0 exported by the watcher" \
  grep -Eq '^export GIT_TERMINAL_PROMPT=0$' "$WATCHER"

# Log lines parsed by the watchman (mailbox_stuck) and the worker-updater: each
# must still exist, and no other log line may start like one of them.
guard() {
  local file="$1" prefix="$2"; shift 2
  local line ok=1 allowed found=0
  while IFS= read -r line; do
    found=1
    for allowed in "$@"; do [ "$line" = "$allowed" ] && continue 2; done
    echo "    unexpected: $line" >> "$RESULTS"; ok=0
  done < <(grep -o "log \"$prefix[^\"]*\"" "$file" | sed 's/^log "//; s/"$//')
  [ "$found" = 1 ] && [ "$ok" = 1 ]
}
check "guard: task <id> (attempt n/N)" \
  guard "$WATCHER" 'task ' 'task $id (attempt $((tries + 1))/$MAX_TRIES)'
check "guard: pushed reply for" guard "$WATCHER" '  pushed reply for ' '  pushed reply for $id'
check "guard: agent settled but wrote no reply file" \
  guard "$WATCHER" '  agent settled' '  agent settled but wrote no reply file'
check "guard: agent did not settle" \
  guard "$WATCHER" '  agent did not' '  agent did not settle (stalled, blocked, or timed out)'
check "guard: could not push" guard "$WATCHER" '  could not push' '  could not push $id — left committed locally'
check "guard: watching" \
  guard "$WATCHER" 'watching ' 'watching $REPO -> agent '"'"'$AGENT'"'"' claim=$CLAIM_WORKER (poll ${POLL}s)'
check "guard: [start-worker] agent '…' ready" \
  guard "$ROOT/start-worker.sh" "agent '\\\$AGENT' ready" "agent '\$AGENT' ready"
check "guard: start-worker log prefix" \
  grep -q "log() { printf '%s  \[start-worker\] %s" "$ROOT/start-worker.sh"
check "guard: watcher log() stamp format" \
  grep -q "log() { printf '%s  %s" "$WATCHER"

# The new lines this change adds must not look like status lines.
check "new lines are not status lines" \
  eval '! grep -E "$STAMP  (task |watching )|$STAMP    (pushed reply for|agent settled|agent did not settle|could not push)" "$SETTINGS_LOG" "$TMP"/*/watcher.log | grep -Ev "  task 2026101[67]-[0-9]{6}-[a-z0-9-]+ \(attempt [12]/2\)\$|    (pushed reply for|could not push) 2026101[67]-|  watching " | grep -q .'

# --- summary -----------------------------------------------------------------------------
cat "$RESULTS"
p="$(grep -c '^PASS' "$RESULTS")"; f="$(grep -c '^FAIL' "$RESULTS")"
echo "---- $p passed, $f failed"
[ "$f" = 0 ]
