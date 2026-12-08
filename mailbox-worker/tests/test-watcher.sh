#!/usr/bin/env bash
# tests/test-watcher.sh — offline tests for mailbox-watcher.sh.
#
# Loads the watcher's functions (the script only runs main() when executed),
# puts a fake `herdr` first on PATH, and uses real git against a throwaway
# bare repo in a temp dir as "origin". Nothing leaves the machine; nothing
# outside the temp dir is touched.
#
#   bash tests/test-watcher.sh        # prints PASS/FAIL lines and a summary

set -u

HERE="$(cd "$(dirname "$0")" && pwd)"
WATCHER="$HERE/../mailbox-watcher.sh"
TMP="$(mktemp -d "${TMPDIR:-/tmp}/watcher-test.XXXXXX")"
RESULTS="$TMP/results"
: > "$RESULTS"

# Keep git away from the user's own config, hooks and signing.
export GIT_CONFIG_NOSYSTEM=1
export GIT_CONFIG_GLOBAL="$TMP/gitconfig"
cat > "$GIT_CONFIG_GLOBAL" <<'EOF'
[user]
	name = watcher-test
	email = watcher-test@example.invalid
[init]
	defaultBranch = main
[advice]
	detachedHead = false
EOF

# --- fake herdr -------------------------------------------------------------
# FAKE_PROMPT  reply | settle | stall | stalled   what `agent prompt` does
#              (stalled / timeout = herdr's error code on stderr)
# FAKE_WAIT    working = `agent wait --until working` succeeds (a slow start)
# FAKE_REPLY_ID  id whose outbox file `reply` writes (in the cwd = repo)
# FAKE_PANE    file whose text `agent read` prints
# FAKE_HOOK    optional file sourced after `reply` (writes more files)
mkdir -p "$TMP/bin"
cat > "$TMP/bin/herdr" <<'EOF'
#!/usr/bin/env bash
echo "$*" | head -c 200 | tr '\n' ' ' >> "$FAKE_CALLS"; echo >> "$FAKE_CALLS"
case "$1 $2" in
  "agent get") exit 0 ;;
  "agent read") [ -f "${FAKE_PANE:-}" ] && cat "$FAKE_PANE"; exit 0 ;;
  "agent wait") [ "${FAKE_WAIT:-none}" = working ] && exit 0; exit 1 ;;   # FAKE_WAIT=working = slow start
  "agent prompt")
    case "${FAKE_PROMPT:-settle}" in
      reply)  printf -- '---\nid: %s\nstatus: done\n---\nok\n' "$FAKE_REPLY_ID" \
                > "outbox/$FAKE_REPLY_ID.md"
              if [ -n "${FAKE_HOOK:-}" ]; then . "$FAKE_HOOK"; fi; exit 0 ;;
      settle) exit 0 ;;
      stall)  exit 1 ;;
      stalled) echo '{"error":{"code":"agent_prompt_stalled","message":"no observed working state"}}' >&2
               exit 1 ;;
      timeout) echo '{"error":{"code":"timeout","message":"caller timeout"}}' >&2
               exit 1 ;;
    esac ;;
esac
exit 0
EOF
chmod +x "$TMP/bin/herdr"
export PATH="$TMP/bin:$PATH"

# --- helpers ----------------------------------------------------------------
pass() { echo "PASS  $*" >> "$RESULTS"; }
fail() { echo "FAIL  $*" >> "$RESULTS"; }
check() {            # check <name> <command...>
  local name="$1"; shift
  if "$@"; then pass "$name"; else fail "$name"; fi
}
eq() { [ "$1" = "$2" ] || { echo "    expected [$2] got [$1]" >> "$RESULTS"; return 1; }; }
log_has() { grep -Eq -- "$1" "$LOG" || { echo "    log lacks /$1/" >> "$RESULTS"; return 1; }; }
log_lacks() { ! grep -Eq -- "$1" "$LOG"; }
prompts() { grep -c '^agent prompt' "$FAKE_CALLS" | tr -d ' '; }
on_remote() { git --git-dir="$REMOTE" cat-file -e "main:outbox/$1.md" 2>/dev/null; }

# 2026-10-17 00:01:23 UTC, the minute of the 17 Oct incident.
NOW0=1792195283
TS='^[0-9]{2}:[0-9]{2}:[0-9]{2}'

# Fresh origin + clone + one inbox task. Sets REPO REMOTE LOG ID, cds into REPO.
setup_repo() {
  local name="$1"
  REMOTE="$TMP/$name/remote.git"
  REPO="$TMP/$name/repo"
  LOG="$TMP/$name/log"
  ID="20261017-000104-newsdesk-digest-1017"
  git init -q --bare "$REMOTE"
  git clone -q "$REMOTE" "$REPO" 2>/dev/null
  cd "$REPO" || exit 1
  mkdir -p inbox outbox .state/attempts .state/pending .state/limit-hits
  echo ".state/" > .gitignore
  printf -- '---\nid: %s\nworker: opus\n---\nDo the digest.\n' "$ID" > "inbox/$ID.md"
  git add -A && git commit -q -m "task: $ID" && git push -q origin HEAD 2>/dev/null
  export FAKE_CALLS="$TMP/$name/calls" FAKE_PANE="$TMP/$name/pane" FAKE_REPLY_ID="$ID"
  : > "$FAKE_CALLS"; : > "$LOG"
  MAILBOX_REPO="$REPO"
}

load_watcher() {
  # shellcheck source=../mailbox-watcher.sh
  source "$WATCHER"
  set +e                                  # the tests check results themselves
  FAKE_NOW=$NOW0
  now_epoch() { echo "$FAKE_NOW"; }
}

poll() { poll_once >> "$LOG" 2>&1; }

# --- 1. parser and pattern unit tests ---------------------------------------
t_parser() {
  load_watcher
  export TZ=UTC
  local n=$NOW0
  check "parse 'resets 3:40am (UTC)'"        eq "$(parse_reset_epoch '5-hour limit reached ∙ resets 3:40am (UTC)' $n)" $((n + 13117))
  check "parse 'resets at 3am (Europe/Vienna)' (CEST = 01:00 UTC)" \
        eq "$(parse_reset_epoch 'limit reached, resets at 3am (Europe/Vienna)' $n)" $((n + 3517))
  check "parse 'resets 03:40' in local zone" eq "$(parse_reset_epoch 'resets 03:40' $n)" $((n + 13117))
  check "parse 'reset at 3pm (UTC).'"        eq "$(parse_reset_epoch 'Claude usage limit reached. Your limit will reset at 3pm (UTC).' $n)" $((n + 53917))
  check "parse 'RESETS 12AM' 83 s ago = just passed" eq "$(parse_reset_epoch 'RESETS 12AM' $n)" $((n - 83))
  check "parse 'resets 3:40am (Etc/UTC)'"    eq "$(parse_reset_epoch 'resets 3:40am (Etc/UTC)' $n)" $((n + 13117))
  check "parse 'resets 3:40am (GMT)'"        eq "$(parse_reset_epoch 'resets 3:40am (GMT)' $n)" $((n + 13117))
  check "parse 'resets 3:40am (Etc/GMT)'"    eq "$(parse_reset_epoch 'resets 3:40am (Etc/GMT)' $n)" $((n + 13117))
  check "parse refuses 'I will reset 2 counters'" eq "$(parse_reset_epoch 'I will reset 2 counters' $n; echo "rc=$?")" "rc=1"
  check "parse refuses 'reset 2 amazing'"    eq "$(parse_reset_epoch 'reset 2 amazing things' $n; echo "rc=$?")" "rc=1"
  check "parse refuses 'resets 3' (no am/pm, no :MM)" eq "$(parse_reset_epoch 'limit reached, resets 3' $n; echo "rc=$?")" "rc=1"
  check "parse uses the last phrase"         eq "$(parse_reset_epoch "$(printf 'resets 9pm (UTC)\nresets 1:15am (UTC)')" $n)" $((n + 4417))
  check "parse refuses 'resets 25:99'"       eq "$(parse_reset_epoch 'resets 25:99' $n; echo "rc=$?")" "rc=1"
  check "parse refuses 'resets 13pm'"        eq "$(parse_reset_epoch 'resets 13pm' $n; echo "rc=$?")" "rc=1"
  check "parse refuses unknown zone"         eq "$(parse_reset_epoch 'resets 3am (Mars/Base)' $n; echo "rc=$?")" "rc=1"
  check "parse refuses no time"              eq "$(parse_reset_epoch "You've hit your limit" $n; echo "rc=$?")" "rc=1"

  check "until = parsed + 1 min"             eq "$(limit_until_epoch 'resets 3:40am (UTC)' $n)" $((n + 13117 + 60))
  check "until falls back to +30 min"        eq "$(limit_until_epoch "You've hit your limit" $n)" $((n + 1800))
  check "until capped at +5 h"               eq "$(limit_until_epoch 'resets 3pm (UTC)' $n)" $((n + 18000))
  check "until: just-passed reset waits 10 min" eq "$(limit_until_epoch 'RESETS 12AM' $n)" $((n + 600))
  # 03:01:30 with a "resets 3am" still on screen: not tomorrow 03:00 (capped 08:01).
  local n3=$((n - 83 + 3 * 3600 + 90))
  check "until: 'resets 3am' at 03:01:30 = 03:11:30" eq "$(limit_until_epoch '5-hour limit reached ∙ resets 3am (UTC)' $n3)" $((n3 + 600))
  check "utc_hhmm"                           eq "$(utc_hhmm $((n + 13177)))" "03:41"

  local s
  for s in '5-hour limit reached ∙ resets 3am' 'Claude usage limit reached|1792209600' \
           "You've hit your limit · resets 3:40am (Europe/Vienna)" 'API Error: 429 Too Many Requests' \
           '429 Too Many Requests' 'Claude usage limit reached. Your limit will reset at 3pm'; do
    check "limit seen in: $s" shows_limit "$s"
  done
  for s in 'Wrote outbox/20261017-000104-newsdesk-digest-1017.md' 'processed 1429 items' '' \
           'GitHub API rate limit was fine' 'processed 429 items' 'Approaching 5-hour limit' \
           'I will reset 2 counters' 'Approaching usage limit · limit reached soon' 'Rate limited, retry later' \
           'resets 3am'; do
    check "no limit in: '$s'" eval '! shows_limit "$s"'
  done
  for s in 'Login expired · Please run /login' 'API Error: 401' 'Unauthorized'; do
    check "login seen in: $s" shows_login "$s"
  done
  check "no login in: 'all fine 14010'" eval '! shows_login "all fine 14010"'

  local pane
  pane="$(printf '%s\n' 'old: 5-hour limit reached ∙ resets 3am' '> A task file is waiting at /r/inbox/X.md.' 'Working…')"
  check "since_prompt keeps only lines after the prompt" eq "$(since_prompt "$pane" X)" "Working…"
  check "since_prompt: whole pane without a prompt" eq "$(since_prompt "$(printf 'a\nb')" X)" "$(printf 'a\nb')"
}

# --- 2. usage limit: not counted, everything waits, then retried -------------
t_limit() {
  setup_repo limit; load_watcher
  export TZ=UTC FAKE_PROMPT=settle
  printf '%s\n' '> A task file is waiting at ...' "$(printf 'x%.0s' $(seq 1 300))" \
    '5-hour limit reached ∙ resets 3:40am (UTC)' > "$FAKE_PANE"
  poll
  check "limit: attempt logged"           log_has "${TS}  task $ID \(attempt 1/2\)$"
  check "limit: exact wait line"          log_has "${TS}    usage limit hit, waiting until 03:41 UTC \(task $ID not counted\)$"
  check "limit: pane dumped"              log_has '^  \| 5-hour limit reached'
  check "limit: dump lines cut to 200"    eq "$(grep '^  | xxx' "$LOG" | awk '{print length($0)}')" 204
  check "limit: attempt not counted"      eq "$(cat .state/attempts/$ID)" 0
  check "limit: limit-until-opus stored"  eq "$(cat .state/limit-until-opus)" $((NOW0 + 13177))
  check "limit: no late-reply wait"       eq "$(ls .state/pending | wc -l | tr -d ' ')" 0

  FAKE_NOW=$((NOW0 + 3600)); poll
  check "limit: no task started while waiting" eq "$(prompts)" 1

  FAKE_NOW=$((NOW0 + 13177)); FAKE_PROMPT=reply; poll
  check "limit: wait-over line"           log_has "${TS}    usage limit wait over, retrying tasks$"
  check "limit: retried as attempt 1/2 again" eq "$(grep -c "task $ID (attempt 1/2)" "$LOG" | tr -d ' ')" 2
  check "limit: reply pushed after reset" log_has "${TS}    pushed reply for $ID$"
  check "limit: reply on origin"          on_remote "$ID"
  check "limit: state cleared"            eval '[ ! -e .state/attempts/$ID ] && [ ! -e .state/limit-until-opus ] && [ ! -e .state/limit-hits/$ID ]'
}

# --- 3. stalled + limit: also not counted ------------------------------------
t_limit_stalled() {
  setup_repo limitstall; load_watcher
  export TZ=UTC FAKE_PROMPT=stall
  echo "You've hit your limit" > "$FAKE_PANE"
  poll
  check "stall+limit: did-not-settle line" log_has "${TS}    agent did not settle"
  check "stall+limit: fallback 30 min"     log_has "${TS}    usage limit hit, waiting until 00:31 UTC \(task $ID not counted\)$"
  check "stall+limit: not counted"         eq "$(cat .state/attempts/$ID)" 0
}

# --- 3c. the prompt never started (dialog in the pane): count, then exit 75 ----
t_restart_on_stall() {
  setup_repo restartstall; load_watcher
  STALL_CHECK_MS=10
  export FAKE_PROMPT=stalled FAKE_WAIT=none
  echo "Teach auto mode about your environment?" > "$FAKE_PANE"
  local rc=0
  ( RESTART_ON_STALL=1; poll ) || rc=$?
  check "restart: exit 75"                  eq "$rc" 75
  check "restart: attempt counted"          eq "$(cat .state/attempts/$ID)" 1
  check "restart: herdr message kept"       log_has "agent_prompt_stalled"
  check "restart: says why"                 log_has "${TS}    prompt never started \\(a dialog in the pane\\?\\): exiting"
  check "restart: error file per lane"      eval '[ -f .state/prompt-err-opus ] && [ ! -e .state/prompt-err ]'
  # a real timeout (herdr code "timeout") never restarts
  export FAKE_PROMPT=timeout; echo 0 > ".state/attempts/$ID"; : > "$LOG"
  rc=0; ( RESTART_ON_STALL=1; poll ) || rc=$?
  check "restart: timeout does not exit"    eq "$rc" 0
  check "restart: timeout no restart line"  log_lacks "prompt never started"
  # a slow start (the agent shows "working" within the check) is left alone
  export FAKE_PROMPT=stalled FAKE_WAIT=working; echo 0 > ".state/attempts/$ID"; : > "$LOG"
  rc=0; ( RESTART_ON_STALL=1; poll ) || rc=$?
  check "restart: slow start does not exit" eq "$rc" 0
  check "restart: slow start line"          log_has "${TS}    slow start: the agent is working now; waiting for it to finish$"
  check "restart: slow start then normal check" log_has "${TS}    agent settled but wrote no reply file"
  # usage limit seen in the pane: wait for it, no pointless restart
  export FAKE_WAIT=none TZ=UTC; echo 0 > ".state/attempts/$ID"; : > "$LOG"
  echo "You've hit your limit" > "$FAKE_PANE"
  rc=0; ( RESTART_ON_STALL=1; poll ) || rc=$?
  check "restart: limit = no exit"          eq "$rc" 0
  rm -f ".state/limit-until-opus"; echo "Teach auto mode about your environment?" > "$FAKE_PANE"
  # default off (only start-worker.sh turns it on)
  echo 0 > ".state/attempts/$ID"; : > "$LOG"
  rc=0; ( poll ) || rc=$?
  check "restart: default off = no exit"    eq "$rc" 0
  grep -q 'MAILBOX_RESTART_ON_STALL=1' "$HERE/../start-worker.sh"
  check "restart: start-worker.sh turns it on" eq "$?" 0
}

# --- 4. settled, no reply, file appears within the grace period ---------------
t_late() {
  setup_repo late; load_watcher
  export FAKE_PROMPT=settle
  echo "Working on the digest…" > "$FAKE_PANE"
  poll
  check "late: settled line kept"         log_has "${TS}    agent settled but wrote no reply file$"
  check "late: waiting line"              log_has "${TS}    waiting for late reply to $ID \(up to 30 min\)$"
  check "late: pane dumped"               log_has '^  \| Working on the digest'
  check "late: not counted yet"           eq "$(cat .state/attempts/$ID)" 0
  check "late: deadline stored"           eq "$(cat .state/pending/$ID)" $((NOW0 + 1800))

  FAKE_NOW=$((NOW0 + 600)); poll
  check "late: not re-prompted while waiting" eq "$(prompts)" 1

  printf -- '---\nid: %s\nstatus: done\n---\nlate\n' "$ID" > "outbox/$ID.md"
  FAKE_NOW=$((NOW0 + 1200)); poll
  check "late: found line"                log_has "${TS}    late reply found for $ID$"
  check "late: pushed line (watchman form)" log_has "${TS}    pushed reply for $ID$"
  check "late: reply on origin"           on_remote "$ID"
  check "late: state cleared"             eval '[ ! -e .state/attempts/$ID ] && [ ! -e .state/pending/$ID ]'
  check "late: still one prompt"          eq "$(prompts)" 1
}

# --- 5. settled, no reply, grace runs out: counted and retried ----------------
t_late_expired() {
  setup_repo lateexp; load_watcher
  export FAKE_PROMPT=settle
  echo "" > "$FAKE_PANE"
  poll
  FAKE_NOW=$((NOW0 + 1800)); poll
  check "expired: counted line"           log_has "${TS}    no late reply to $ID \(attempt 1/2 counted\)$"
  check "expired: retried as 2/2"         log_has "${TS}  task $ID \(attempt 2/2\)$"
  check "expired: two prompts"            eq "$(prompts)" 2
  FAKE_NOW=$((NOW0 + 3600)); poll
  check "expired: parked after 2 counted" eq "$(cat .state/attempts/$ID)" 2
  check "expired: no third prompt"        eq "$(prompts)" 2
}

# --- 6. parked task whose reply shows up later -------------------------------
t_parked() {
  setup_repo parked; load_watcher
  echo 2 > ".state/attempts/$ID"
  printf -- '---\nid: %s\nstatus: done\n---\nafter reset\n' "$ID" > "outbox/$ID.md"
  poll
  check "parked: found line"              log_has "${TS}    late reply found for $ID$"
  check "parked: pushed line"             log_has "${TS}    pushed reply for $ID$"
  check "parked: reply on origin"         on_remote "$ID"
  check "parked: counter cleared"         eval '[ ! -e .state/attempts/$ID ]'
  check "parked: agent not prompted"      eq "$(prompts)" 0
  poll
  check "parked: pushed once only"        eq "$(grep -c 'pushed reply' "$LOG" | tr -d ' ')" 1
}

# --- 7. normal success path unchanged ----------------------------------------
t_normal() {
  setup_repo normal; load_watcher
  export FAKE_PROMPT=reply
  poll
  check "normal: attempt line"            log_has "${TS}  task $ID \(attempt 1/2\)$"
  check "normal: pushed line"             log_has "${TS}    pushed reply for $ID$"
  check "normal: no late/limit lines"     log_lacks 'late|limit|waiting|  \| '
  check "normal: reply on origin"         on_remote "$ID"
  check "normal: commit message"          eq "$(git --git-dir="$REMOTE" log -1 --format=%s main)" "reply: $ID"
  check "normal: counter cleared"         eval '[ ! -e .state/attempts/$ID ]'
  poll
  check "normal: answered task left alone" eq "$(prompts)" 1
}

# --- 8. login problem in the pane --------------------------------------------
t_login() {
  setup_repo login; load_watcher
  export FAKE_PROMPT=settle
  echo "Login expired · Please run /login" > "$FAKE_PANE"
  poll
  check "login: login line"               log_has "${TS}    login problem seen in pane for $ID$"
  check "login: phrase in pane dump"      log_has '^  \| Login expired · Please run /login'
  check "login: not treated as limit"     log_lacks 'usage limit hit'
}

# --- 9. other lane, and a pane that keeps "mentioning" a limit -----------------
t_misc() {
  setup_repo misc; load_watcher
  export TZ=UTC FAKE_PROMPT=settle
  echo "You've hit your limit" > "$FAKE_PANE"
  echo 10 > ".state/limit-hits/$ID"
  poll
  check "guard: truthful line after 10 limit waits" log_has "${TS}    usage-limit text seen 10 times for $ID — not waiting for it again, handling as no reply$"
  check "guard: then held for a late reply" log_has "${TS}    waiting for late reply to $ID"
  check "guard: no limit-until"           eval '[ ! -e .state/limit-until-opus ]'

  setup_repo lane; load_watcher
  sed -i.bak 's/worker: opus/worker: fable/' "inbox/$ID.md" && rm -f "inbox/$ID.md.bak"
  poll
  check "lane: fable task ignored by opus watcher" eq "$(prompts)" 0
}

# --- 10. stale limit text from an earlier task is ignored ---------------------
t_stale() {
  setup_repo stale; load_watcher
  export TZ=UTC FAKE_PROMPT=settle
  printf '%s\n' '5-hour limit reached ∙ resets 3am (UTC)' '' \
    "> A task file is waiting at $REPO/inbox/$ID.md." 'Working on the digest…' > "$FAKE_PANE"
  poll
  check "stale: no limit wait"            log_lacks 'usage limit hit'
  check "stale: held for late reply"      log_has "${TS}    waiting for late reply to $ID"
  check "stale: no limit file"            eval '[ ! -e .state/limit-until-opus ]'
}

# --- 11. limit file is per lane ----------------------------------------------
t_lanes() {
  setup_repo lanes; load_watcher
  export TZ=UTC FAKE_PROMPT=settle
  echo "You've hit your limit" > "$FAKE_PANE"
  poll
  check "lanes: opus lane waits"          eval '[ -e .state/limit-until-opus ]'
  local fid="20261017-000200-fable-digest"
  printf -- '---\nid: %s\nworker: fable\n---\nx\n' "$fid" > "inbox/$fid.md"
  git add -A && git commit -q -m "task: $fid" && git push -q origin HEAD 2>/dev/null
  (
    export MAILBOX_CLAIM_WORKER=fable FAKE_PROMPT=reply FAKE_REPLY_ID="$fid"
    load_watcher
    poll
  )
  check "lanes: fable lane not blocked"   log_has "${TS}    pushed reply for $fid$"
  check "lanes: no fable limit file"      eval '[ ! -e .state/limit-until-fable ]'
}

# --- 12. late reply swept into another reply's commit -------------------------
t_swept() {
  setup_repo swept; load_watcher
  local a="$ID" b="20261017-000001-earlier-task"
  printf -- '---\nid: %s\n---\nb\n' "$b" > "inbox/$b.md"
  git add -A && git commit -q -m "task: $b" && git push -q origin HEAD 2>/dev/null
  echo 2 > ".state/attempts/$a"                       # A parked
  # B is answered; while it ran, A's late reply landed too. git add -A takes both.
  printf 'printf -- "late\\n" > "outbox/%s.md"\n' "$a" > "$TMP/swept-hook"
  export FAKE_PROMPT=reply FAKE_REPLY_ID="$b" FAKE_HOOK="$TMP/swept-hook"
  poll
  unset FAKE_HOOK
  check "swept: B pushed"                 log_has "${TS}    pushed reply for $b$"
  check "swept: A explained"              log_has "${TS}    late reply for $a went out with another commit$"
  check "swept: A counted as pushed"      log_has "${TS}    pushed reply for $a$"
  check "swept: A on origin"              on_remote "$a"
  check "swept: A state cleared"          eval '[ ! -e .state/attempts/$a ]'
}

# --- 13. late reply committed locally but not pushed --------------------------
t_committed() {
  setup_repo committed; load_watcher
  echo 2 > ".state/attempts/$ID"
  printf -- '---\nid: %s\n---\nlate\n' "$ID" > "outbox/$ID.md"
  git add -A && git commit -q -m "reply: $ID (local)"
  poll
  check "committed: explained"            log_has "${TS}    late reply for $ID is committed but not pushed, pushing$"
  check "committed: pushed line"          log_has "${TS}    pushed reply for $ID$"
  check "committed: on origin"            on_remote "$ID"
  check "committed: state cleared"        eval '[ ! -e .state/attempts/$ID ]'
}

# --- 14. unreadable state files ----------------------------------------------
t_garbage() {
  setup_repo garbage; load_watcher
  export FAKE_PROMPT=settle
  echo "abc" > ".state/pending/$ID"
  echo "" > ".state/attempts/$ID"
  poll
  check "garbage: bad deadline = expired" log_has "${TS}    no late reply to $ID \(attempt 1/2 counted\)$"
  check "garbage: task retried"           log_has "${TS}  task $ID \(attempt 2/2\)$"
  echo "x" > ".state/limit-until-opus"
  poll
  check "garbage: bad limit file dropped" eval '[ ! -e .state/limit-until-opus ]'
  check "garbage: no temp files left"     eq "$(find .state -name '*.tmp.*' | wc -l | tr -d ' ')" 0
}

# --- 15. normal, limit and late paths under bash -euo pipefail -----------------
t_strict() {
  {
    printf 'source "%s"\n' "$WATCHER"
    printf 'now_epoch() { echo "$FAKE_NOW"; }\n'
    printf 'cd "$1"\n'
    printf 'poll_once\n'
  } > "$TMP/strict.sh"
  strict() { bash -euo pipefail "$TMP/strict.sh" "$REPO" >> "$LOG" 2>&1; }
  export TZ=UTC

  setup_repo strictnormal; export FAKE_PROMPT=reply FAKE_NOW=$NOW0
  check "strict normal: exit 0"           strict
  check "strict normal: pushed"           log_has "${TS}    pushed reply for $ID$"

  setup_repo strictlimit; export FAKE_PROMPT=settle FAKE_NOW=$NOW0
  echo '5-hour limit reached ∙ resets 3:40am (UTC)' > "$FAKE_PANE"
  check "strict limit: exit 0"            strict
  check "strict limit: wait line"         log_has "${TS}    usage limit hit, waiting until 03:41 UTC \(task $ID not counted\)$"
  check "strict limit: waiting poll exit 0" strict
  check "strict limit: one prompt while waiting" eq "$(prompts)" 1
  export FAKE_NOW=$((NOW0 + 13177)) FAKE_PROMPT=reply
  check "strict limit: after reset exit 0" strict
  check "strict limit: pushed after reset" log_has "${TS}    pushed reply for $ID$"

  setup_repo strictlate; export FAKE_PROMPT=settle FAKE_NOW=$NOW0
  echo 'Working…' > "$FAKE_PANE"
  check "strict late: exit 0"             strict
  check "strict late: waiting line"       log_has "${TS}    waiting for late reply to $ID"
  printf -- '---\nid: %s\n---\nlate\n' "$ID" > "outbox/$ID.md"
  export FAKE_NOW=$((NOW0 + 600))
  check "strict late: second poll exit 0" strict
  check "strict late: pushed"             log_has "${TS}    pushed reply for $ID$"
  export FAKE_NOW=$((NOW0 + 1200))
  check "strict late: idle poll exit 0"   strict
}

# --- 16. the script still runs main() when executed --------------------------
t_main() {
  local out
  out="$(MAILBOX_REPO="$TMP/nowhere" bash "$WATCHER" 2>&1)"
  check "main: still checks its config when run" eq "$out" "$(date -u +%H:%M:%S)  ERROR: $TMP/nowhere is not a git checkout"
}

for t in t_parser t_limit t_limit_stalled t_restart_on_stall t_late t_late_expired t_parked t_normal t_login t_misc \
         t_stale t_lanes t_swept t_committed t_garbage t_strict t_main; do
  ( "$t" ) || fail "$t crashed (rc=$?)"
done

cat "$RESULTS"
p="$(grep -c '^PASS' "$RESULTS" | tr -d ' ')"
f="$(grep -c '^FAIL' "$RESULTS" | tr -d ' ')"
echo "----"
echo "$p passed, $f failed   (temp dir: $TMP)"
[ "$f" = 0 ]
