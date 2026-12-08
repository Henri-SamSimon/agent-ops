#!/bin/bash
# Tests for box_job.sh with a local folder as the "worker box" (no ssh, no network, fake gh).
# A GitHub origin is simulated with url.<local>.insteadOf. Run: bash test_box_job.sh
set -u
HERE="$(cd "$(dirname "$0")" && pwd)"
T="$(cd "$(mktemp -d)" && pwd -P)"
trap 'rm -rf "$T"' EXIT
F="$T/boxhome"; mkdir -p "$F" "$T/bin"
cat > "$T/bin/fakessh" <<EOF
#!/bin/bash
cd "$F" && eval "\$*"
EOF
# fake worker: args --repo <id> --model <m> <job>; behaviour from the brief's first word
cat > "$T/bin/box-run-worker" <<EOF
#!/bin/bash
cd "$F/\$2/wt-\$5" || exit 9
read -r what
c() { git -c user.email=w@w -c user.name=w commit -qm "\$1"; }
case "\$what" in
  work) echo x > work.md; git add work.md; c work;;
  partial) echo x > part.md; git add part.md; c part; exit 1;;
  nothing) exit 0;;
  fail) exit 1;;
  workflow) mkdir -p .github/workflows; echo x > .github/workflows/x.yml; git add .github; c wf;;
  ghfile) echo x > .github; git add .github; c ghfile;;
  workflow8) mkdir -p .github/workflows; echo x > ".github/workflows/\303\251.yml"; git add .github; c wf;;
  rogue) git checkout -q --orphan tmp && echo r > r.md && git add r.md && c rogue && git checkout -q -B "\$5";;
  tag) echo x > t.md; git add t.md; c t; git tag evil;;
  touchprivate) mkdir -p private; echo x > private/new.md; git add private; c private;;
  touchPRIVATE) mkdir -p PRIVATE; echo x > PRIVATE/new.md; git add PRIVATE; c private;;
  touchdata) echo x > desk/data.json; git add desk; c data;;
  mergework) git checkout -q -b side; echo a > a.md; git add a.md; c a; git checkout -q "\$5"; echo b > b.md; git add b.md; c b; git -c user.email=w@w -c user.name=w merge -q --no-ff side -m m;;
  twobad) echo a > a.md; git add a.md; c one; mkdir -p private; echo x > private/new.md; git add private; c two;;
  deskfile) git rm -q -r desk; echo x > desk; git add desk; c deskfile;;
  twowork) echo a > a.md; git add a.md; c one; echo b > desk/tool.py; git add desk; c two;;
  bigwf) mkdir -p big .github/workflows; for i in \$(seq 1 3000); do echo \$i > big/f\$i.md; done; echo x > .github/workflows/x.yml; git add -A; c big;;
esac
EOF
cat > "$T/bin/gh" <<'EOF'
#!/bin/bash
if [ "$1 $2" = "repo view" ]; then echo "${GH_VIS:-PRIVATE}"; exit 0; fi
echo "$@" > "$GH_LOG"; echo "https://github.com/x/y/pull/1"
EOF
chmod +x "$T/bin/"*
export PATH="$T/bin:$PATH" BOX_SSH_CMD="$T/bin/fakessh" BOX_URL_PREFIX="$F/" GH_LOG="$T/gh.log"
mkrepo() {  # mkrepo <name> [github]
  git init -q --bare -b main "$T/$1-origin.git"
  git clone -q "$T/$1-origin.git" "$T/$1" 2>/dev/null
  git -C "$T/$1" -c user.email=t@t -c user.name=t commit -q --allow-empty -m base
  git -C "$T/$1" push -q origin HEAD:main
  git -C "$T/$1" remote set-head origin main
  if [ "${2:-}" = github ]; then
    git -C "$T/$1" remote set-url origin "https://github.com/x/$1.git"
    git -C "$T/$1" config "url.$T/$1-origin.git.insteadOf" "https://github.com/x/$1.git"
  fi
}
mkrepo proj github
mkrepo Plain_Repo
mkdir -p "$T/nogit"; git init -q "$T/local"; git -C "$T/local" -c user.email=t@t -c user.name=t commit -q --allow-empty -m l
D="$HERE/box_job.sh"
fails=0
ok()  { echo "ok   $1"; }
bad() { echo "FAIL $1"; fails=$((fails+1)); }
brief() { echo "$1" > "$T/b-$1.txt"; echo "$T/b-$1.txt"; }
expect() {  # expect <exit> <text> <args...>
  local want="$1" text="$2"; shift 2; local out got
  out="$(bash "$D" "$@" 2>&1)"; got=$?
  if [ "$got" = "$want" ] && printf '%s' "$out" | grep -q -- "$text"; then ok "$* -> $want"
  else bad "$* -> want $want got $got: $out"; fi
}
originmain() { git --git-dir="$T/$1-origin.git" rev-parse main; }
m0="$(originmain proj)"
# the full path: GitHub origin -> draft PR
expect 0 "draft PR: https://github.com/x/y/pull/1" "$T/proj" job1 "$(brief work)" --scratch "$T/s1"
git --git-dir="$T/proj-origin.git" rev-parse -q --verify refs/heads/box/job1 >/dev/null && ok "box/job1 pushed" || bad "not pushed"
[ "$(originmain proj)" = "$m0" ] && ok "main unchanged" || bad "main moved"
grep -q -- "--draft --base main --head box/job1" "$GH_LOG" && ok "draft PR box/job1 -> main" || bad "gh args"
[ -d "$F/proj/repo.git" ] && ok "bare repo made on the worker box" || bad "no bare repo"
expect 2 "exists on the Mac" "$T/proj" job1 "$(brief work)"
# second job reuses the worker box repo; model passed through
expect 0 "draft PR" "$T/proj" job2 "$(brief work)" --model opus --scratch "$T/s2"
grep -q "model opus" "$GH_LOG" && ok "model in the PR body" || bad "model"
# no GitHub origin: ends at the fetched branch; id from the folder name
expect 0 "no GitHub origin: done at branch box/j3" "$T/Plain_Repo" j3 "$(brief work)"
[ -d "$F/plain-repo/repo.git" ] && ok "id plain-repo" || bad "id"
expect 0 "no GitHub origin" "$T/local" j4 "$(brief work)"
# worker failed but committed: still fetched, PR says the exit
expect 0 "draft PR" "$T/proj" j5 "$(brief partial)"
grep -q "worker exit 1" "$GH_LOG" && ok "PR body names the worker exit" || bad "exit not in PR"
# refusals
expect 2 "made no commits" "$T/proj" j6 "$(brief nothing)"
git -C "$T/proj" rev-parse -q --verify refs/heads/box/j6 >/dev/null && bad "empty ref kept" || ok "empty ref removed"
expect 4 "failed and made no commits" "$T/proj" j7 "$(brief fail)"
expect 2 "changes .github/" "$T/proj" j8 "$(brief workflow)"
git --git-dir="$T/proj-origin.git" rev-parse -q --verify refs/heads/box/j8 >/dev/null && bad "workflow branch pushed" || ok "workflow branch not pushed"
expect 2 "changes .github/" "$T/proj" j8b "$(printf 'workflow8\n' > "$T/b-w8.txt"; echo "$T/b-w8.txt")"
expect 2 "changes .github/" "$T/proj" j8c "$(brief ghfile)"
expect 2 "changes .github/" "$T/proj" j8d "$(brief bigwf)"
git --git-dir="$T/proj-origin.git" rev-parse -q --verify refs/heads/box/j8d >/dev/null && bad "big workflow branch pushed" || ok "big workflow branch not pushed"
expect 2 "does not start from the base" "$T/proj" j9 "$(brief rogue)"
expect 0 "draft PR" "$T/proj" j10 "$(brief tag)"
git -C "$T/proj" rev-parse -q --verify refs/tags/evil >/dev/null && bad "tag fetched" || ok "no tags fetched"
# a repo with GitHub workflows: no push before the critic
mkrepo wfrepo github
mkdir -p "$T/wfrepo/.github/workflows"; echo x > "$T/wfrepo/.github/workflows/ci.yml"
git -C "$T/wfrepo" add .github; git -C "$T/wfrepo" -c user.email=t@t -c user.name=t commit -qm wf
OW="$T/wfrepo-origin.git"; git --git-dir="$OW" fetch -q "$T/wfrepo" +HEAD:refs/heads/main
expect 0 "has GitHub workflows: done at branch box/jw" "$T/wfrepo" jw "$(brief work)"
git --git-dir="$OW" rev-parse -q --verify refs/heads/box/jw >/dev/null && bad "workflow repo pushed" || ok "workflow repo not pushed"
# a public repo: no push, no PR
GH_VIS=PUBLIC expect 0 "not known to be private (PUBLIC): done at branch box/jpub" "$T/proj" jpub "$(brief work)"
git --git-dir="$T/proj-origin.git" rev-parse -q --verify refs/heads/box/jpub >/dev/null && bad "public repo pushed" || ok "public repo not pushed"
expect 2 "bad job name" "$T/proj" main "$(brief work)"
expect 2 "bad job name" "$T/proj" "a;b" "$(brief work)"
expect 2 "bad job name" "$T/proj" Job "$(brief work)"
expect 2 "bad model" "$T/proj" j11 "$(brief work)" --model gpt
expect 2 "not a git checkout" "$T/nogit" j12 "$(brief work)"
expect 2 "no brief" "$T/proj" j13 "$T/missing.txt"
mkdir -p "$T/x"; git init -q "$T/x/notes"
expect 2 "Notes" "$T/x/notes" j14 "$(brief work)"
git -C "$T/local" remote add origin "https://github.com/owner/notes.git"
expect 2 "Notes" "$T/local" j15 "$(brief work)"
git -C "$T/local" remote set-url origin "https://github.com/x/NOTES-v2.git"
expect 2 "Notes" "$T/local" j16 "$(brief work)"
# agent-ops (public showcase) refused
mkdir -p "$T/z"; git init -q "$T/z/agent-ops"
expect 2 "agent-ops" "$T/z/agent-ops" j17 "$(brief work)"
git -C "$T/local" remote set-url origin "https://github.com/x/Agent-Ops.git"
expect 2 "agent-ops" "$T/local" j18 "$(brief work)"
git -C "$T/local" remote remove origin
# a job name used on the worker box before: refused, the worker box base ref does not move
git -C "$T/proj" branch -q -D box/job2
b2="$(git --git-dir="$F/proj/repo.git" rev-parse base-job2)"
O="$T/proj-origin.git"; nc="$(git --git-dir="$O" -c user.email=t@t -c user.name=t commit-tree -p main -m newer "$(git --git-dir="$O" rev-parse "main^{tree}")")"; git --git-dir="$O" update-ref refs/heads/main "$nc"
expect 2 "used on the worker box before" "$T/proj" job2 "$(brief work)"
[ "$(git --git-dir="$F/proj/repo.git" rev-parse base-job2)" = "$b2" ] && ok "base-job2 unchanged" || bad "base-job2 moved"
# another Mac repo with the same folder name: refused
mkdir -p "$T/other"; git init -q "$T/other/proj"; git -C "$T/other/proj" -c user.email=t@t -c user.name=t commit -q --allow-empty -m o
expect 2 "belongs to another Mac repo" "$T/other/proj" j19 "$(brief work)"
# ---- private mode (a listed repo: no history, excluded paths never sent, rebuilt on the real base)
mkrepo notes-v2 github
P="$T/notes-v2"; G=(-c user.email=t@t -c user.name=t)
mkdir -p "$P/private" "$P/desk"; echo secret-old > "$P/private/old.md"; git -C "$P" add private; git -C "$P" "${G[@]}" commit -qm old
oldblob="$(git -C "$P" rev-parse HEAD:private/old.md)"
git -C "$P" rm -q private/old.md; mkdir -p "$P/private"; echo private > "$P/private/a.md"; echo '{"k":1}' > "$P/desk/data.json"; echo code > "$P/desk/tool.py"
git -C "$P" add -A; git -C "$P" "${G[@]}" commit -qm real
O="$T/notes-v2-origin.git"; git --git-dir="$O" fetch -q "$P" HEAD:refs/heads/main 2>/dev/null || git --git-dir="$O" fetch -q "$P" +HEAD:refs/heads/main
pbase="$(git --git-dir="$O" rev-parse main)"
printf '%s private/\n%s desk/data.json\n' "$P" "$P" > "$T/private.txt"
expect 2 "Notes" "$P" pj0 "$(brief work)"   # without the list: refused as before
export BOX_PRIVATE_LIST="$T/private.txt"
expect 0 "private mode: 1 worker commits rebuilt" "$P" pj1 "$(brief work)"
DG="$F/notes-v2/repo.git"
[ "$(git --git-dir="$DG" rev-list --count base-pj1)" = 1 ] && ok "worker box base has no history" || bad "worker box base has history"
git --git-dir="$DG" ls-tree -r --name-only base-pj1 | grep -q -i -e '^private/' -e '^desk/data.json$' && bad "excluded path on the worker box" || ok "no excluded path on the worker box"
git --git-dir="$DG" ls-tree -r --name-only base-pj1 | grep -qx desk/tool.py && ok "other files sent" || bad "desk/tool.py missing"
git --git-dir="$DG" cat-file -e "$oldblob" 2>/dev/null && bad "old history object on the worker box" || ok "no old history object on the worker box"
[ "$(git -C "$P" rev-parse box/pj1^)" = "$pbase" ] && ok "box/pj1 sits on the real base" || bad "box/pj1 parent"
[ "$(git -C "$P" diff --name-only "$pbase" box/pj1)" = work.md ] && ok "same diff (work.md only)" || bad "diff differs"
[ "$(git -C "$P" show box/pj1:desk/data.json)" = '{"k":1}' ] && ok "real tree keeps desk/data.json" || bad "data.json lost"
[ "$(git -C "$P" show box/pj1:private/a.md)" = private ] && ok "real tree keeps private/a.md" || bad "private/a.md lost"
git -C "$P" rev-parse -q --verify refs/box-raw/pj1 >/dev/null && bad "raw ref kept" || ok "raw ref removed"
git --git-dir="$O" rev-parse -q --verify refs/heads/box/pj1 >/dev/null && ok "real-based branch pushed" || bad "not pushed"
[ "$(git --git-dir="$O" rev-parse box/pj1^)" = "$pbase" ] && ok "pushed branch has the real history" || bad "pushed branch is the worker box base"
expect 0 "private mode: 2 worker commits rebuilt" "$P" pj2 "$(brief twowork)"
[ "$(git -C "$P" rev-list --count "$pbase..box/pj2")" = 2 ] && ok "2 commits rebuilt" || bad "commit count"
[ "$(git -C "$P" log -1 --format=%s box/pj2)" = two ] && ok "message kept" || bad "message"
expect 2 "touches an excluded path" "$P" pj3 "$(brief touchprivate)"
git -C "$P" rev-parse -q --verify refs/heads/box/pj3 >/dev/null && bad "box/pj3 made" || ok "no box/pj3"
git -C "$P" rev-parse -q --verify refs/box-raw/pj3 >/dev/null && ok "raw kept for a look" || bad "raw missing"
expect 2 "touches an excluded path" "$P" pj4 "$(brief touchPRIVATE)"
expect 2 "touches an excluded path" "$P" pj5 "$(brief touchdata)"
expect 2 "touches an excluded path" "$P" pj7 "$(brief twobad)"
expect 2 "has merge commits" "$P" pj9 "$(brief mergework)"
# the old Notes repo stays refused even when listed (HOME points at the test folder)
mkdir -p "$T/hd"; git init -q "$T/hd/notes"; git -C "$T/hd/notes" -c user.email=t@t -c user.name=t commit -q --allow-empty -m d
printf '%s private/\n' "$T/hd/notes" > "$T/private-old.txt"
HOME="$T/hd" BOX_PRIVATE_LIST="$T/private-old.txt" expect 2 "Notes repo" "$T/hd/notes" pj10 "$(brief work)"
# a file where the real base keeps an excluded entry under a folder: the same-diff check stops it
expect 3 "differs from the worker's diff" "$P" pj8 "$(brief deskfile)"
git -C "$P" rev-parse -q --verify refs/heads/box/pj8 >/dev/null && bad "box/pj8 made" || ok "no box/pj8"
expect 2 "exists on the Mac" "$P" pj3 "$(brief work)"
printf '%s ../x\n' "$P" > "$T/badlist.txt"
BOX_PRIVATE_LIST="$T/badlist.txt" expect 2 "bad private list" "$P" pj6 "$(brief work)"
# 4 parallel private-mode jobs on a GitHub-origin repo whose origin moved: all succeed
O2="$T/notes-v2-origin.git"; nc2="$(git --git-dir="$O2" -c user.email=t@t -c user.name=t commit-tree -p main -m moved "$(git --git-dir="$O2" rev-parse "main^{tree}")")"; git --git-dir="$O2" update-ref refs/heads/main "$nc2"
pids=""; for k in 1 2 3 4; do bash "$D" "$P" pq$k "$(brief work)" --scratch "$T/spq$k" > "$T/pq$k.out" 2>&1 & pids="$pids $!"; done
pf=0; for p in $pids; do wait "$p" || pf=$((pf+1)); done
[ "$pf" = 0 ] && ok "4 parallel private-mode jobs exit 0" || bad "private parallel: $pf failed: $(cat "$T"/pq*.out)"
unset BOX_PRIVATE_LIST
# 4 parallel first jobs on a new repo: all succeed, one worker box repo
mkrepo par
pids=""; for k in 1 2 3 4; do bash "$D" "$T/par" pp$k "$(brief work)" --scratch "$T/spp$k" > "$T/pp$k.out" 2>&1 & pids="$pids $!"; done
pf=0; for p in $pids; do wait "$p" || pf=$((pf+1)); done
[ "$pf" = 0 ] && ok "4 parallel first jobs exit 0" || bad "parallel: $pf failed: $(cat "$T"/pp*.out)"
[ "$(ls -d "$F/par/"repo.git* | wc -l | tr -d ' ')" = 1 ] && ok "one worker box repo, no leftovers" || bad "leftovers: $(ls "$F/par")"
# preflight: a mounted Windows drive is refused (pattern read from box_job.sh, sample /proc/mounts lines)
mpat="$(sed -n 's/.*grep -qE "\([^"]*\)" \/proc\/mounts.*/\1/p' "$D")"
[ -n "$mpat" ] && ok "mount pattern found" || bad "no mount pattern"
for l in 'C:\134 /c 9p rw,aname=drvfs;path=C:\ 0 0' 'C:\134 /mnt/c 9p rw,dirsync 0 0' 'drvfs /mnt/d 9p rw 0 0' 'D: /data drvfs rw 0 0' 'x /mnt/share/Windows 9p rw 0 0'; do
  printf '%s\n' "$l" | grep -qE "$mpat" && ok "refused: $l" || bad "missed: $l"
done
for l in 'none /mnt/wsl tmpfs rw 0 0' 'none /mnt/wslg tmpfs rw 0 0' '/dev/sdc / ext4 rw 0 0'; do
  printf '%s\n' "$l" | grep -qE "$mpat" && bad "wrongly refused: $l" || ok "allowed: $l"
done
git -C "$T/proj" for-each-ref --format='%(refname)' | grep -q -e box-base -e base- && bad "stray base ref on the Mac" || ok "no base ref on the Mac"
exit $fails
