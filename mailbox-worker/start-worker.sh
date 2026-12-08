#!/usr/bin/env bash
# start-worker.sh — bring up the mailbox worker and keep it in the foreground.
#
# Idempotent: safe to run when things are already up. Ensures a Herdr workspace
# exists, a Claude agent named $AGENT is live in it, then execs the watcher.
#
# Intended to be launched by systemd (see herdr-worker.service), but works fine
# by hand for testing:  ./start-worker.sh
#
# IMPORTANT: run `claude` once interactively in $REPO before using this, to
# accept the trust dialog and log in. This script cannot answer those prompts.

set -euo pipefail

REPO="${MAILBOX_REPO:-$HOME/mailbox-repo}"
AGENT="${MAILBOX_AGENT:-claude-worker}"
WATCHER="${MAILBOX_WATCHER:-$REPO/mailbox-watcher.sh}"

log() { printf '%s  [start-worker] %s\n' "$(date -u +%H:%M:%S)" "$*"; }
die() { printf '%s  [start-worker] ERROR: %s\n' "$(date -u +%H:%M:%S)" "$*" >&2; exit 1; }

for cmd in herdr claude git jq; do
  command -v "$cmd" >/dev/null 2>&1 || die "$cmd not on PATH"
done
[ -d "$REPO/.git" ] || die "$REPO is not a git checkout"
[ -x "$WATCHER" ]   || die "$WATCHER missing or not executable"

# In the container nothing starts Herdr for us, so start a headless server if none answers
# (this step lived only in the server copy until 24 Nov 2026; an install without it looped).
if ! herdr workspace list >/dev/null 2>&1; then
  log "starting headless Herdr server"
  mkdir -p "$REPO/.state"
  nohup herdr server >>"$REPO/.state/herdr-server.log" 2>&1 &
  for _ in $(seq 1 30); do
    herdr workspace list >/dev/null 2>&1 && break
    sleep 1
  done
  herdr workspace list >/dev/null 2>&1 || die "Herdr server did not come up (see $REPO/.state/herdr-server.log)"
fi

if herdr agent get "$AGENT" >/dev/null 2>&1; then
  log "agent '$AGENT' already live — reusing it"
else
  log "no live agent '$AGENT' — creating workspace and starting one"

  created="$(herdr workspace create --cwd "$REPO" --label mailbox --no-focus)"
  pane_id="$(printf '%s\n' "$created" | jq -r '.result.root_pane.pane_id')"
  [ -n "$pane_id" ] && [ "$pane_id" != "null" ] || die "could not read new pane id"
  log "workspace pane $pane_id"

  # agent start returns only once Herdr has detected Claude and marked it ready.
  # If Claude stops to ask something (trust, login, update), this fails — which
  # is what we want: systemd retries, and the pane is left on screen to inspect.
  if ! herdr agent start "$AGENT" --kind claude --pane "$pane_id" >/dev/null; then
    log "agent did not become ready — current pane contents:"
    herdr pane read "$pane_id" --source visible --lines 30 | sed 's/^/  | /' || true
    die "start it by hand once (cd $REPO && claude) to clear any prompt"
  fi
  log "agent '$AGENT' ready"
fi

log "handing off to watcher"
# RESTART_ON_STALL=1: Docker (restart: unless-stopped) restarts this container, so an exit 75
# after a prompt that never started gives the retry a fresh Claude session (MAILBOX.md).
exec env MAILBOX_REPO="$REPO" MAILBOX_AGENT="$AGENT" MAILBOX_CLAIM_WORKER=opus MAILBOX_RESTART_ON_STALL=1 "$WATCHER"
