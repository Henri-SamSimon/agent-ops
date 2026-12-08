# xreview: the analyzer

## Summary

Before new work counts as done, a second AI from a *different* family checks it: Grok (through
the Cursor command-line tool, *Kommandozeilenprogramm*) and, for the most critical work, Fable
(through the Claude CLI). A reviewer from the builder's own family tends to share its blind
spots; a different family catches other mistakes. The analyzer only reads: it never writes files
or runs commands. It checks code, documents, configs and plans against their brief and sources,
using one checklist for good code and good structure (the same headings as
`schema/WORKFLOW.md` §3b; a test keeps them in sync).

It answers with one verdict, and the exit code tells the caller what to do:

| verdict | meaning | exit |
|---|---|---|
| `PASS` | nothing meaning-changing left: merge or continue | 0 |
| `FIX` | findings to fix (bugs, gaps, wrong facts, too complex, too rigid, missing tests), then the next round | 10 |
| `STOP` | the output itself would send, publish, pay, agree, delete or change a safety rule, or a real security hole; or the round limit is used up: ask the owner | 20 |
| `FAILED` | the analyzer itself failed (no answer, garbled answer, wrong model, pool at its stop, bad input): no automatic action, goes to the owner | 30 |

Only meaning-changing findings count, no nitpicks. "Too complex" is a finding just like "wrong",
always with the simpler way. For code there is no PASS without a green test result.

The owner always gets a two-line note first, for example:

```
Analyzer strict round 1: FIX (grok-4.7-high-fast, $0.031 est.): Sunday 18:00 is hard-coded in weekly_report.py
Next: fix the findings, then review again as the next round (a simple fix needs no review).
```

Cost: Grok and Composer draw on Cursor's own pool, Fable on the Claude subscription; nothing is
paid per review on top. The rule that protects the pools is a **stop percentage per pool**
(`pools`), not a dollar cap. Risks: a reviewer can be wrong (that's why strict has two passes and
critical has three stages), and the Cursor CLI runs with the user `builder`'s rights (see
"Safety").

The policy in the owner's words (which tier for what, rounds, the pool rule, Fable) lives in
`schema/BUILD-STRATEGY.md` §6; this file is the mechanics; the numbers are only in
`config.json`.

Goal lines: P1 (agent system), S8 (cost stays in the pots). Standing rule 1 ("independent
review") and rule 3 (the balance rule is checked).

## Critic first, Grok last (the owner, 25 Nov 2026)

The owner's decision (source (in the private ops repo),
spec (in the private ops repo)): a fresh Claude critic (Opus 5.5 strict,
Sonnet 5.5 light; no session or builder context) reviews every change first, for the gate and for
`xreview.py review` (the notes app's PRs use `review`). Grok runs only after a critic PASS, and only for the
important list (HIGH or security; safety rules, the merge gate, the analyzer; the notes app's desk lock
and memory store; money, messages to others, deletion; server deploys): at night by default, by
day only when the manager marks the work urgent (at most 4 a day, the owner 2 Dec 2026: "build all 4"; design S, the owner 26 Nov 2026,
the owner (in the private ops repo), proposal (in the private ops repo); details in "Grok at night" below).

- **Both `gate` and `review` send the critic job first** (tier `critic`, pass `CRITIC` in
  `prompt.md`, one Claude pass, no fallback model). `strength` strict (`critic.model_strict`,
  Opus) for HIGH, `--security`, important work and strict or critical tiers; else light
  (`critic.model_light`, Sonnet). Quick and light reviews now end with the critic, and so does
  a strict tier or a Fable-built PR off the important list (with the Opus critic, no Grok).
- **Important** = HIGH, `--security`, `--important`, `--tier critical` (`review`), or a diff
  touching an `important.paths` pattern on its old or new side (renames count; a name like
  `CLAUDE.md` or `*send*.py` matches the file name, `mergegate/` a folder anywhere; a diff header
  that can't be parsed counts as important). Only then, and only after a critic PASS, the
  second job runs: `strict` (Grok A + B), or the asked critical stage. Critical stages 2 and 3
  run without a new critic (the chain's critic ran before stage 1).
- **Routing in the critic's prompt:** the worker adds two facts the critic reads: "important
  list: yes/no" and "night re-check follows: yes/no". Off the list, a change that touches money,
  messages to other people, deletion or safety rules gets a STOP "important list: needs Grok;
  rerun with --important" (a path the list does not name). That STOP is a routing answer, not a
  content STOP for the owner: rerun the gate or `review` with `--important`. `uncertain` is only for a
  queued critic PASS.
- **`review` may run two stages** (critic, then Grok) and prints both answers; its exit code is
  the last stage's. The Grok stage starts at its own round 1 (the worker raises it from Grok's
  history).
- **Deploy order:** merge first (the PR is HIGH, so the old gate runs strict, which works with
  both workers), then deploy the worker and the server config at once. The new gate sends nothing
  to a worker without the `critic` feature; the new worker refuses the old `day` tier. Between
  the two steps every merge fails closed. The deploy is done only when
  `ssh builder python3 ~/.local/lib/xreview/xreview.py features` lists `critic`; trust no merge
  before that. For a merge, `--important` goes to the merge gate's
  command, which passes it on to `gate`.
- **Grok at night (design S).** The Grok stage of important work (the gate and `review` send
  it with `important: true`) runs only in the night window (worker clock), as strict A + B on the
  night model. By day the worker answers FAILED `night only` with no model call and no round
  used: "run the merge gate in the night window, or with --urgent". The manager's night gate runs
  merge important PRs. With `--urgent "<reason>"` (the manager's call; `safe_merge.py --urgent`
  passes it on) the day Grok stage is one pass on `tiers.light`'s model (a critical stage runs
  whole), at most `urgent.max_per_day` per Vienna day. A critical chain by day uses 2 urgent runs
  (stage 1 and stage 3; Fable's stage 2 is no Grok stage). The count comes from `reviews.jsonl`: today's
  results with an `urgent` field and a real verdict (PASS, FIX, STOP), so a timeout or a refusal
  uses no slot; a broken line is skipped, an unreadable log refuses. The note says `urgent Grok
  run N of M today: <reason>` (M = `urgent.max_per_day`, 4 since 2 Dec 2026), and a gate PASS is queued for the full Grok night re-check after the
  merge. A new gate sends nothing to a worker without the `night_only` feature.
- **Rounds:** the critic's rounds (and the old `day` rounds) and the other rounds count apart,
  each under `max_significant_rounds` / the convergence rule; grants count on the whole label.
- **Night re-check:** by day, a MEDIUM gate job off the important list carries `night_tier:
  critic`; its PASS writes the whole reviewed input to `critic.night_queue/<label>-<head12>.json`
  for the strict critic's night re-check (`uncertain` findings travel with it and don't block;
  anywhere else they count as must). LOW is never queued. If the write fails the answer is
  FAILED.
- `gate` prints `review tier critic` or `review tier strict` (the last stage that ran) on stderr;
  `safe_merge.py` refuses a merge that ended with the critic for HIGH, `--security` or `--important`. The gate
  sends nothing to a worker that lacks the `critic` feature.

## Tiers

| tier | passes | model (`config.json` `tiers`) | for |
|---|---|---|---|
| skip | none, xreview isn't called | — | typos, log lines, index entries (the caller decides) |
| quick | 1 | the light critic (`critic.model_light`, Sonnet; Opus when strict strength applies); `tiers.quick` (`grok-4.7-medium`) only for `selftest` | small changes |
| light | 1 | the light critic, as quick; `tiers.light` is used only for critical stage 3 (below) | a normal feature or bug fix |
| strict | the strict critic (Opus) first; then, only for the important list and after a critic PASS, 2 Grok passes **in parallel**: A = correctness, facts against sources, tests against the brief; B = logic gaps, simplicity, structure, risk. The worse verdict counts; any FAILED pass = FAILED | `grok-4.7-high-fast` ×2 | architecture, security, data model, rule files |
| critic | 1 (pass `CRITIC` in `prompt.md`) | `critic.model_light` (Sonnet) or `critic.model_strict` (Opus): a fresh Claude agent (no tools, no session, empty folder) | stage 1 of every `gate` and `review` (above); no fallback model |
| critical | 3 stages, called one by one (`--stage`), each must PASS before the next: 1 = strict (A+B), 2 = Fable alone, 3 = one final Grok pass on the final version (`tiers.light`, `grok-4.7-high-fast`; `grok-4.7-high` at night). The critic runs once, before stage 1 | Grok, then `claude-fable-5-2` | the merge gate, root runner, sudoers, secrets, anything that reaches other people |

- **Day mode (15–25 Nov 2026)** was replaced by the critic (above); stored `day` rounds count as
  critic rounds.
- **The builder's model raises the tier (the owner, 12 Nov 2026).** `review` and `gate` take
  `--built-by <model id>` (`gate` also reads a `Built-by: <model>` line from the PR text). Its
  default tier comes from `built_by_default_tier` (Haiku, Sonnet → quick; Opus → light;
  Fable → strict; an unrecognised id → `built_by_unknown_tier`, light). The tier that runs is the
  **highest** of the asked tier, the risk floor and that default: it never lowers a tier, and
  without `--built-by` nothing changes. `review` may leave out `--tier` when `--built-by` is
  given. The builder loop passes the build's model; record and log keep `built_by` and
  `tier_reason` (which of the three won), for the two-week check.
- **Night models (the owner, 12 Nov 2026).** Between `night.from` and `night.to` (`night.tz`,
  23:00–07:30 Vienna) each planned model is swapped by `night.swap` (a note says so). Meant:
  `grok-4.7-high-fast` → `grok-4.7-high`, slower and about half the price, fine when nobody
  waits (its `timeout_s` is 1800: it timed out at 420 s on PR #99 on 4 Nov). The swap is **on
  since 25 Nov 2026**: the selftest gave 3 of 4 on 12 and 25 Nov (planted-bug STOP instead of
  FIX, the bug found), and the cockpit manager counted it as passed on the owner's choice of Grok high
  at night (selftest (in the private ops repo),
  the owner (in the private ops repo)). Watch the night STOPs in
  t; on STOPs for non-deletion code set `swap` back to `{}`. A model forced with `--model`
  (selftest) is never swapped.
- **Quick model:** `grok-4.7-medium` gave a wrong verdict on one selftest sample on 4 Nov. It
  stays in `tiers.quick.model` until the integration step reruns the selftest
  (`xreview.py selftest --model grok-4.7-medium`); if it doesn't pass all samples, it becomes
  `composer-2.5`.
- **GPT is off** (`gpt_enabled: false`): Cursor's "Other Models" pool is empty. When the owner turns
  it on, critical stage 2 uses `gpt_model` instead of Fable.
- **Fable is pinned** to exactly `claude-fable-5-2`. Before stage 2, a canary call ("Reply OK")
  runs; if it fails, or if the CLI's `modelUsage` names anything other than exactly that id, or
  `is_error` is true, the review is FAILED with the reason. Fable never falls back to another
  model.
- **Fallbacks (quick and light only):** if a Grok call can't answer (quota, timeout, model
  unavailable), the models in `fallbacks` (`composer-2.5`) are tried, still under the pool rule.
  Strict and critical never fall back: if the tier's model fails, that pass is FAILED (no
  fallback model may carry a strict PASS). A garbled answer never moves on to a fallback: it is
  FAILED.
- **Critical stages run in order:** stage 1 starts a chain; stage 2 or 3 runs only if the label's
  history holds a PASS of the stage before it since the last stage 1 (the author may fix between
  stages). Otherwise FAILED, reason `stage order`, no model call. Only the LAST stage N-1 entry
  counts (a later FIX of that stage blocks stage N again).
- **Stages are bound to the content:** each history entry stores `output_sha` (sha256 of the
  output). Stage N runs only on the same output that passed stage N-1, or on a changed one when
  the caller passes `--answers` explaining the change; then both hashes are recorded
  (`prev_output_sha`, `output_sha`) and the note says so. A change without answers = FAILED,
  reason `stage content changed` (rerun from stage 1, or explain it). The owner accepts that an
  explained change between stages is not re-reviewed by the earlier stage.
- **These guarantees hold only through the server worker:** the history lives in builder's state
  dir on the server, which no caller can write. With `--local` the history is in the caller's own
  folder and could be forged, so `review --local --tier critical --stage 2|3` is refused (FAILED,
  reason `local critical stage`); rounds under `--local` are a convenience, not a guarantee.
- A history file that can't be read makes the review FAILED (reason `history corrupt`), so a
  broken file can never reset a round or drop a stage.
- `head_sha`: the gate sends the PR head; `review --head-sha SHA` may name the commit. It is
  kept in the result, the log, the history and the record's front matter.
- **Collapsed diff lines:** before the cut rule, a file deleted whole (every body line a
  removal) becomes `deleted: <path> (<N> lines)` and a pure rename (100 %, no hunk, no mode
  change) becomes `renamed: <from> -> <to>`; everything else stays verbatim. prompt.md tells the
  reviewer what these lines mean.
- Prompt sections: the shared rules, then `### PASS A` and `### PASS B` (used only by strict's
  two passes; single passes see the rules alone, which cover everything).

## Rounds and history

> **Since 3 Dec 2026 (results only, PR #229): review rounds never wait for the owner.** This note
> states the new behaviour. Where the text below, the verdict table above or
> `schema/BUILD-STRATEGY.md` §6 still says "ask the owner" or "goes to the owner" for a round limit or a
> FAILED, `close`, `max_per_branch`, or "at most 2 judge rounds per stage and 3 per label",
> this note wins. The full text follows in its own docs PR (with the code it was longer than
> the reviewer's input limit of 120 KB).
> - A budget per label replaces the judge's caps and the owner's grants: `judge.max_rounds_per_label`
>   (12 stored model rounds, both stages) and `judge.max_usd_per_label` ($15 of logged
>   `cost_usd`), counted from `judge.budget_counts_from`. A higher number or a later date
>   needs the owner's yes.
> - The budget is checked before every model round of a gate or review job. Used up = no
>   round; the judge is asked once per head and may answer only `redesign` or `park`. A budget
>   that can't be counted (unreadable log, or a whole row of the label with no readable cost)
>   = FAILED with no model call. A FAILED round that reached a model, a failed judge call and
>   a damaged log line that names the label in full each count as $5
>   (`pool_reading.unknown_line_usd`). A damaged line that names no label charges nobody: the
>   status line and the budget text show "N damaged log lines, repair the log". This small
>   under-count is accepted, because every append now starts on a fresh line.
> - Worst case per label: 12 stored rounds from the date (plus one per grant line of the owner);
>   $15 plus the cost of the last round and of that stop's judge calls.
> - The judge answers `round`, `redesign` or `park` (`park` replaces `close`). A parked label
>   runs no round in either stage: "parked: <reason>. Goes on the results page. Nobody asks the owner."
> - A round-limit STOP or a FAILED goes to the session or its manager, never to the owner. A reviewer
>   content STOP for a message, for money or with no class goes to the owner; any other content STOP
>   goes to the manager. `grant-round` stays the owner's emergency tool (one round).
> - The budget, the round judge and the owner hold are described in the docs PR that follows;
>   until it merges, `xreview/judge.md` and the code are the source.

- The caller passes `--round N` (1 = the first review). A significant rework is the next round;
  a simple fix (wording, typo, link) is not reviewed again and counts as PASS.
- `max_significant_rounds` (3): round 4 or later answers `STOP` ("round 4 stopped: <reason>.
  The session decides (BUILD-STRATEGY §6).", e.g. "round 7 stopped: hard cap 6 reached. The session decides (BUILD-STRATEGY §6).") without calling a model, unless the convergence rule below lets it run. For critical the count runs across the whole chain.
- `max_rounds_converging` (6; must be >= `max_significant_rounds`), the convergence rule (the owner,
  11 Nov 2026): past the cap a round still runs, up to this number, only while the count of
  "must" findings in the label's stored rounds fell every round from the cap onward (e.g. 5 → 3
  → 2 lets round 4 run; 5 → 3 → 3 stops). Otherwise `STOP`, and the note says why: `not
  converging (must findings X → Y)`, `hard cap N reached`, or missing/unreadable history (fail
  closed). Musts are counted distinct: the same kind and place reported by both passes of a
  strict round counts once. Outside critical a PASS starts a fresh count (the gate re-reviewing a
  new head after a PASS whose merge was refused for another reason). What happens after a STOP:
  `schema/BUILD-STRATEGY.md` §6 (the round judge decides, below, for the merge gate and, since
  2 Dec 2026, for every other review label too; with no judge answer the session splits or
  skips).
- **The gate counts rounds per branch** (the owner, 15 Nov 2026). Its label is `br-<head branch>`
  for a plain name (letters, digits, `_ . -`, at most 61 characters, not 32 hex digits); any
  other name becomes `br-` plus the first 32 hex digits of its sha256, and a plain label is
  never 32 hex digits, so two branches never share a label), so closing a PR and
  reopening the same branch as a new PR keeps the rounds. Labels starting `br-` and `pr<N>`
  belong to the gate: any other job using one is FAILED (`bad input`), so a cheap `review` PASS
  can't start a fresh count under the gate's label. The gate
  also sends the labels `pr<N>` of every PR on that branch (`gh pr list --head <branch> --state
  all`) as `history_labels`, so rounds stored before this change still count (if that list
  doesn't show the PR itself, or shows more than 50 PRs, the gate exits 30 instead); the history is
  then read from all of them, oldest first by time, and new rounds go only under `br-<branch>`.
  Before it sends anything, the gate asks the worker what it understands
  (`xreview.py features` over ssh); a worker without `history_labels` (an older one has no
  `features` command at all) makes the gate exit 30 with nothing sent, so an older worker never
  stores a round under `br-<branch>` without the older rounds. As a second check, an answer
  without `history_labels_read` also makes the gate exit 30. A gate round whose history can't be written is FAILED (an unstored round
  would not count).
- **The owner's own grant** (the owner, 15 Nov 2026; since 27 Nov his own lever only, nobody asks him for
  it: "Yes to all three", `raw/owner/2026-11-27/2026-11-27-round-judge-q1-q3-yes-owner.md`).
  Past a round-limit STOP his unused grant runs first, before any judge ask and outside the
  judge's cap:

  ```
  python3 xreview/xreview.py grant-round --branch daybrief-v1-3-delivery --reason "the judge's close was wrong"
  python3 xreview/xreview.py grant-round --label box-sandbox-v4 --reason "one small fix slip left"
  ```

  `--branch` is for the merge gate (label `br-<branch>`); `--label` (the owner, 2 Dec 2026) is for any
  other review label, never `br-…` or `pr<N>`, so one branch never has two grant records.

  The owner runs this himself in a terminal on the Mac. It refuses without a terminal (so a job or an
  agent can't run it); on top, Claude Code's guard hook (`.claude/hooks/guard_bash.py`) blocks
  `xreview.py grant-round` / `grant-store`, any use of the grant records over `ssh builder`, and
  writes into `~/.local/state/xreview` over `ssh builder` (the owner, 16 Nov 2026, source (in the private ops repo)). It shows the branch (or label) and reason, and asks him to type the name again. It then
  sends the grant over `ssh builder` to `xreview.py grant-store`, which appends one dated line
  (`at`, `branch`, `label`, `reason`, `by`; `branch` is null for a `--label` grant) to
  `<state_dir>/grants/<label>.jsonl` (append-only, never rewritten). The next run of that
  branch or label past the STOP runs one model round (the
  note says "runs on the owner's grant k of n"); that round is stored with `granted: true`, which uses
  the grant up. The owner's grants left = his lines (`by` not `auto`, not `judge`) minus the stored
  `granted` rounds without a `judge_grant` or (old) `auto_grant` mark; the round after it
  is judged by the same rule again (so normally STOP again). Only a limit stop (hard cap, musts
  not shrinking) can be granted past: "history missing" or "history unreadable" always stays
  STOP, grant or not. A FAILED round before the model
  ran (e.g. the pool rule) stores nothing and uses no grant; a granted day PASS whose
  night-queue write fails is stored as FAILED and does use it (fail closed). A gate job without
  a `br-` label and `history_labels` (an older gate client) is FAILED as bad input. A missing file = no grant; an unreadable file or line = no
  grant either (STOP, fail closed, the note says "grant record unreadable"). Gate jobs and
  `review` jobs can use a grant (since 2 Dec 2026; before, only gate jobs). For a `review` job
  the caller's `--round` may be at most this stage's stored rounds + 1 (PASS rounds included, except critical stage PASSes):
  a round raised past them (e.g. over the hard cap with rounds missing, also after an earlier
  PASS) is "history missing", never a grant. Any round that ends FAILED without being stored (e.g. every model timed out)
  uses no grant, and its log line now says `granted: false` with the note "used no grant"
  (brief 2026-11-18; before, the log said `granted: true` although the history never counted it).
- **The round judge** (the owner, 27 Nov 2026: "yes to all three",
  `raw/owner/2026-11-27/2026-11-27-round-judge-yes-owner.md`; config `judge`, rules in `judge.md`;
  it replaces the auto-grant; since 2 Dec 2026 for every review label, not only the gate, and
  with the size test, below). At a limit STOP with no unused grant, the worker asks one
  fresh Claude judge (`judge.model`) once per label, stage (critic or Grok) and head. It reads
  this stage's rounds since the last PASS and answers `{"decision": "round"|"redesign"|"close",
  "reason": "<one line>"}`. Only `round` unlocks: one line `by: "judge"` in the grant record,
  written before the round, which is stored with `judge_grant: true`. `redesign` and `close`
  are no grant: the STOP stands and its summary names the answer. Every answer (also `failed`,
  `unreadable`) is the `judge` field of the result's `reviews.jsonl` line. No ask (the note
  says why) unless: `enabled`; fewer than `max_per_branch` (3 at most) judge lines on the
  label and fewer than 2 in this stage (`JUDGE_STAGE_MAX`, the owner, 2 Dec 2026: "2 more rounds of
  patch maybe"); for a Grok round the Cursor pool under `pool_max_pct` (65 %); for a gate job
  `--tests-passed-on` is the exact head (`judge_evidence`; the old key is read for one release);
  for a `review` job a full 40-hex `--head-sha` and, when the diff changes code, a `--tests` log
  (what the caller says, like the gate's evidence; see "Known gaps"); `reviews.jsonl` has no answer yet for
  this label, stage and head (unreadable = asked); and on a PR touching `gate_paths` no Grok
  round by day with `--urgent` (Grok strict every round there). No ask after a reviewer's
  content STOP or with a missing or unreadable history. No ask either after a `redesign` or
  `close` answer on this label and stage since its last PASS, also on a new head (cockpit, 28 Nov:
  stricter than spec v2 §3, kept because it fails closed); only the owner's own grant or a PASS opens it
  again. So a new head pushed only to ask the judge again gets no ask. An unwritten judge line = no round; a
  judged round that FAILED unstored leaves its line for the next run (limits checked again).
  `xreview.py judge-log` lists the answers for "t" (`auto-grants` = alias).
  **The size test** (the owner, 2 Dec 2026: "It's the analyzer actually has to figure out, is this a
  complicated issue that maybe needs actually a rebuild, or is it a really simple issue that can
  be patched? Thus, we will grant 1 or 2 more rounds of patching.",
  source (in the private ops repo)): the judge rates the open
  musts. Small and local (one place, a clear fix, a fix slip, a pinned setting, wording or a
  source) = `round`, even when a code must came back 3 rounds in a row; the code caps it at 2
  extra rounds per stage. Structural (the same design flaw in new places, a wrong trust boundary
  or state model, a fix across many parts) = `redesign`. Rules text: `judge.md`. `grant-store`
  refuses `by: "auto"` and `by: "judge"`; old auto lines are only read.
- **Known gaps (not closed by code):** the judge's tests evidence (`--tests-passed-on`) is what
  the caller says: safe_merge passes it only after its own test run, but a hand-run gate could
  claim it and use up that head's one ask (the merge itself still needs safe_merge's suites).
  Whoever can run `ssh builder` (the owner's Mac, so also an
  agent there) could call `grant-store` directly or edit the state dir; renaming the branch for
  the same work starts a new count; and a PASS still starts a fresh count, so a gate run by hand
  on a near-empty diff could reset it. The rule text (BUILD-STRATEGY §6) forbids all three for
  agents; a hard barrier would be a block in the cockpit's command guard, which is the owner's call.
  For a `review` job (since 2 Dec 2026) the gaps are wider, because no safe_merge stands behind
  it: the `--tests` log is any non-empty text, not tied to the head; an output with no
  `diff --git` header counts as "not code", so it needs no tests log; and a fresh label (or a
  new `--head-sha` per run, within the caps) starts a new count or a new ask. The same rule text
  forbids these tricks; the code caps (2 per stage, 3 per label) still hold per label. Night
  re-check jobs are `review` jobs too; they start at round 1 on their own `night-…` label, so
  they rarely reach the limit, and the same rules apply to them.
- **With the critic:** a critic PASS is a PASS too and starts a fresh count of critic rounds;
  Grok's rounds after it are counted on their own. `br-…` labels belong to gate jobs only; the
  night re-check submits under its own label (`night-…`).
- The caller's round is not trusted alone: the round used is the larger of `--round` and
  1 + the label's stored FIX/STOP verdicts (PASS entries, e.g. earlier critical stages, use no
  round). The note says when it was raised. For the merge gate the round comes from the history
  only (lesson from #217, 27 Nov 2026: a wrong `--rework-round` gave "history missing"): 1 + the
  stage's stored FIX/STOP verdicts since its last PASS outside critical; a different caller
  number is only noted.
- Strict (and critical stage 1) always runs both passes; `--passes A` or `--passes B` is ignored
  with a note (a single pass could PASS with the other never run).
- **History against oscillation**: every verdict is stored per label in
  `<state_dir>/reviews/<label>/<n>.json`. The next review of that label gets the earlier rounds'
  findings (and the author's answers, `--answers FILE`) in its prompt, with the sentence:
  "Earlier rounds found these; parts that exist because of them are not too_complex unless you
  name a simpler way that still fixes them." Selftest runs keep no history.

## Night re-check (the owner, 15 Nov 2026; simpler shape 20 Nov 2026)

Brief `2026-11-16-night-recheck`; shape and the owner's yes: `briefs/2026-11-20-night-recheck-simpler-design.md`.
Lines from outside this folder's diff are quoted in `raw/system/2026-11-20-night-recheck-v2-sources.md`.

- **One process per night.** `xreview-night.timer` (user unit of builder) starts
  `night_recheck.py run` at 23:05 Vienna time. It reviews the queued day PASSes in `critic.night_queue`,
  oldest first, with each entry's `night_tier` (`critic` = the strict critic, Opus, since 25 Nov
  2026; older entries `strict` = Grok A + B) under the label `night-<label>-<head12>`, one round without round
  history, with the day's "uncertain" findings as the author's notes. It stops when the queue is
  empty or a brake fires; no review starts after the start deadline (`min_minutes_to_start`
  before `night_recheck.to`).
- **One append-only log** (config `night_recheck.log`: `~/.local/state/xreview/night-recheck.jsonl`; JSON lines): `night` and `end` per run, `start`
  before and `result` after each review, `skip` for a file that can never be reviewed (not a queue
  entry, or a `night_tier` other than critic or strict), `given_up` for a version out of attempts. A queue
  file is done when the log has a PASS, FIX or STOP for its name plus sha256; files are never moved
  (a changed file is a new version and is checked again). A `start` without a `result` (the
  process was killed) counts as a failed attempt; each version gets at most `max_attempts`.
- **Brakes** (config `night_recheck`): `max_reviews` per run; no start with less than
  `min_minutes_to_start` left; the pool rule with `pool_headroom_pct` of room for the day; the same
  failure `same_error_max` times in a row; a failed file waits for the next night. `enabled: false`
  = the next run reviews nothing.
- **One review at a time:** before each review it waits for `server.lock_file` (every
  `lock_poll_s`, until the start deadline) and releases it after; between two reviews it pauses
  `gap_after_review_s` (90 s, longer than the worker's 60 s timer), so a queued day job gets in. A
  `review --local` started by hand takes no lock, so it also waits while `/proc` shows one. A
  second `run` at the same time stops at once (`<log>.lock`).
- **FIX or STOP** is a finding against merged code: written down only. The job never changes code,
  merges, rolls back or sends anything.
- **Morning (Mac):** The owner's first `t` runs `python3 xreview/night_pull.py --repo <ops-repo>`.
  It reads the night's lines with `night_recheck.show_cmd` (`night_recheck.py show --night D`),
  renders the report and files it once into `raw/reports/night-recheck/D.md` after `to`, when the
  run's `end` line is there (or three hours after `to` for a killed run, past the service's 10 h limit also on the night the clocks go forward). A filed report is never touched.
- **Off:** `systemctl --user disable --now xreview-night.timer` (or `enabled: false`).

## The pool rule (the owner, 5 and 10 Nov 2026)

Cursor bills two pools: "Cursor models" (Grok, Composer) and "Other Models" (GPT). Each model in
`models` names its `pool` (Fable: none). Before every review the analyzer reads the owner's readings in
`pool_reading.state_file` (`~/.config/xreview/pools.json`) and refuses (FAILED, no model call) a
model whose pool's **estimate** is at or over its `stop_pct` (`cursor` 70 % since 25 Nov 2026, before 80 %; `other` 70 %).

**Weekly pool (X Subscription, the owner 24 Nov 2026: "Yes, weekly 80 %").** Since 24 Nov the Cursor
models come from SpaceXAI's X Subscription: one **weekly** pool shared with the owner's own Grok and Cursor
use, reset at a per-account time shown at grok.com/dashboard → Usage. So the Cursor stop is 80 %
(20 % of each week stays for the owner), and a reading may carry `"resets_at"` (the next reset, as the
dashboard shows it): once that time has passed, the estimate starts again from 0 + own spend + blind
margin since the reset. A `resets_at` before the reading, more than 8 days after it, or unreadable is
ignored (the older, higher estimate stays). The reading itself still expires after
`max_reading_age_h` (168 h), so the owner (or a session reading the dashboard) gives one reading a week.
Only the cursor pool restarts; the other pool (third-party models, prepaid, not part of the weekly
pool) always keeps its reading. `pct_per_usd` (0.35) is the old monthly Pro factor; the weekly pool's
size is not published, so the factor is unverified (it may err either way, most of all right after a
reset) until two weekly readings recalibrate it.

**The estimate** (the owner, 15 Nov 2026: "can we automize this check", option A): last real reading
+ the analyzer's own logged spend since then × the pool's `pct_per_usd` + `blind_pct_per_day` ×
days since the reading (for use the analyzer can't see, e.g. the owner's own Cursor use), capped at
100. The spend comes from the server's `reviews.jsonl` (per part: model → pool, `cost_usd`; a
review counts unless it *ended* before the reading, `at` + `duration_s`; every failed attempt on
a pooled model, e.g. a timeout before a fallback, counts `unknown_line_usd`). `--local` runs on
the Mac keep their own log and are covered only by the blind margin. `pct_per_usd`
0.35 comes from two clean windows between readings: 10 → 13 Nov 21 % for $62.27 and 13 → 15
Nov 19 % for $55.20 (5 → 10 Nov crosses the 7 Nov reset and was left out); the other pool has
no data and uses the same factor. Re-calibrate when the estimate and a real reading drift apart.

**Fail closed:** a missing file, a reading older than `max_reading_age_h` (168 h), one dated in
the future or out of 0..100, or a `reviews.jsonl` that can't be read counts as stopped (the last one with its own message,
"reviews.jsonl can't be read", since a new reading would not help). A log
line, time, model or cost that can't be read (also NaN) counts as `unknown_line_usd` ($5) for every pool,
so damage can only raise the estimate. A reading after the pool's monthly reset brings the
estimate back down; there is no automatic reset.

**pools.json** (not in git; Cursor's CLI reports no pool %). Written by the owner from the dashboard,
or by a Claude session that reads Cursor's Settings → Plan & Usage page in the Cursor app (read
only, the owner allows the app for that session); `source` says who read it:

```json
{"cursor_models_pct": 54, "other_models_pct": 100, "read_at": "2026-11-15T14:52Z", "source": "the owner, dashboard"}
{"cursor_models_pct": 12, "other_models_pct": 100, "read_at": "2026-11-26T08:10Z", "resets_at": "2026-12-01T00:00Z", "source": "the owner, grok.com/dashboard"}
```

Status line for every briefing: `ssh builder python3 ~/.local/lib/xreview/xreview.py status`.
It ends with "fresh Cursor reading wanted" when the reading is older than `nudge_after_h`
(72 h) or a pool's estimate is within `nudge_margin_pct` (10) below its stop (a pool already
past its stop stays stopped until a reading after its reset, so it doesn't ask every day):

```
xreview: cursor pool ~62% est. (54 read + 5.2 own + 3.0 blind; stop 80%), other pool ~100% est. (100 read + 0.0 own + 3.0 blind; stop 70%) · read 2026-11-15 14:52Z, 36 h old · GPT off · critical stage 2: claude-fable-5-2
```

## How to run it

```
# any output, from the Mac (default: sent to the server worker over ssh builder)
python3 xreview/xreview.py review --tier light --label card-12 --round 1 \
    --brief brief.md --output change.diff --source notes.md --tests verify.log
python3 xreview/xreview.py review --tier critical --stage 2 --label card-104 --round 2 \
    --brief brief.md --output change.diff --tests verify.log --answers answers.md
# --local: run the passes in this process (the server runner does this as builder)
# --record-dir <ops-repo>: also write the markdown record into that checkout

# before a merge (safe_merge.py calls this; interface unchanged)
python3 xreview/xreview.py gate --pr 57 --risk HIGH [--security] [--tier quick|light|strict] [--rework-round K]

# choose the quick model: the samples against one model
python3 xreview/xreview.py selftest --model grok-4.7-medium
```

- `review` prints the two-line note, the findings, then the JSON answer; the exit code is the
  verdict's. All files the output relies on go in round 1 (`--source`). `--tests` is the test
  run's output (repeatable: several logs are joined, each under its file name): a code output (a diff touching a script file) without it gets FIX "tests not
  shown".
- `gate`: MEDIUM → light, HIGH → strict, `--security` → strict, `--tier` may raise that tier, never lower it (a lower one is replaced by the mapping, with a note); LOW (without
  `--security` or `--tier`) exits 0 at once ("LOW: no second checker"), because safe_merge never
  calls it for LOW. The gate fetches the diff, head commit and PR description (the brief;
  `--spec FILE` overrides) with `gh`, labels the review `br-<head branch>` (see "Rounds and
  history"), round = `--rework-round` + 1,
  and tells the reviewer that safe_merge already ran all test suites green on that commit. It
  reads the head before the diff, after the diff and again after the answer; if it moved, exit
  30. It prints `reviewed head <sha>` on stderr; `mergegate/safe_merge.py` merges only that
  exact commit.
- `submit` (server, builder) takes one job JSON on stdin, drops it into the inbox and waits for
  the worker's answer; `status` prints the status line.
- `grant-round --branch NAME | --label LABEL --reason TEXT` is **the owner's step only** (see "Rounds and history");
  `grant-store` is its server half (one grant JSON on stdin).

## Cited files (brief 2026-11-17-reviewer-cited-files, the owner's option 2)

The reviewer sees only the diff. When a PR states a fact that is already on `main` and cites
the file (`daybrief/model.py:6`, a deploy log in `raw/system/`), it used to flag "claim has no
source" as a must; that caused most late rounds on #169 and #179. Now the gate (on the Mac,
inside the PR worktree where the merge gate runs it) reads the cited files **from the PR head
commit with git** (`git ls-tree` / `git cat-file`, never the working tree) and sends them as one
read-only source, "Cited files (at PR head <sha>)". `review --cite-repo DIR [--head-sha SHA]`
does the same for any review. `prompt.md` says a claim is sourced when that section shows it.

- **What counts:** in added lines only (inside hunks; the file comes from the `diff --git` line), relative Markdown links (resolved from the file holding
  the link, `#L6-L9` anchors kept) and backticked repo paths with an optional `:6`, `:6-7` or a
  following "line(s) 6–7". Links with a scheme, anchors only, absolute, `~` and `..`-escaping
  paths are not files. A path that is not a plain file at the head is skipped silently; files the
  diff changes are left out (the reviewer sees them).
- **Whole small files or nothing** (simpler design of 21 Nov, the owner's option A of 22 Nov): a
  cited file up to `max_file_bytes` (16000; its size comes from `git ls-tree -l`, before reading)
  is shown whole; a bigger one is never read. The cited lines are only a hint in the header
  (`=== daybrief/model.py (cited: line 6) ===`); no line windows, no line numbers.
- **Never sent:** secret-like names (`.env*`, `*.env`, keys, `*token*`, `*secret*`,
  `*credential*`, `.ssh/` …), binary files, and every raw line `tools/content_check.py` (plus
  the worker's own key patterns) refuses: such a line becomes `[line hidden by the content
  check]`; then each block, and the whole section, is checked once more exactly as it is sent;
  still refused = left out. The deny list is used when the machine has one (as content_check
  itself); without it the gate prints "deny list not found". A diff header that can't be parsed
  (quoted or spaced path) = no section.
- **The checker is main's, pinned:** `cited.py` loads `tools/content_check.py` and
  the tools modules it imports (`briefings.py`, `common.py`, `gitstore.py`) by absolute path
  from the checkout that holds its own `xreview/`, and only when all four equal `origin/main`
  there (tracked, unchanged, not hidden). The merge gate's `trusted_tools` (`mergegate/`) pins
  the same four files, so a PR can never weaken the check that
  screens its cited files. Missing or not pinned = nothing included.
- **One list, one budget (`config.json` `cited`):** at most `max_files` (12) files, all within
  `max_total_bytes` (40000) and never more than the smaller `max_prompt_bytes` minus brief, diff,
  tests and `prompt_reserve_bytes` (30000, for the rules and earlier rounds), so the diff itself
  is not cut for it. Once the next file doesn't fit, it and every later one are only counted; the
  section ends with "N more cited files not shown (cap)" (no paths), and that line counts against
  the same budget. If earlier rounds still leave too little room, the worker replaces the section
  with "(left out: the prompt has no room for it this round)" before it would cut the diff. The
  gate prints one `xreview: cited <path>: included (...)` / `not included (...)` line per path
  (local only).
- A day PASS takes the section into the night queue, so the strict night re-check sees the same
  files. `enabled: false` = no section.

## How a job flows

```
Mac: xreview.py review / gate                 server, user builder
 └─ job JSON ── ssh builder … submit ──► inbox/<job>.json
                                          xreview.timer (every minute) → run-review:
                                           ├─ checks the job (tier, stage, passes, label, round)
                                           ├─ round over the limit → STOP, no model
                                           ├─ reads pools.json → FAILED if a pool is at its stop
                                           ├─ builds the prompt: rules, earlier rounds, facts,
                                           │   brief, sources, test result, output (all framed as data)
                                           ├─ runs the pass(es); strict: A and B at the same time
                                           ├─ strict JSON or FAILED; worst verdict counts
                                           ├─ stores the verdict in reviews/<label>/, one log line
 answer ◄──────────────────────────────── outbox/<job>.json (with the record text)
 └─ prints the note, writes the record (--record-dir), exits 0/10/20/30
```

`review --local` runs exactly the same library code (`xreview_lib.handle`) in-process; the
builder runner uses that on the server (`~/.local/lib/xreview/xreview.py review --local …`).

## Logging (trace rule)

- Server log: `<state_dir>/reviews.jsonl`, one JSON line per verdict (label, tier, stage,
  round, passes, verdict, models, tokens, estimated cost, per-pass parts, failure, reason,
  notes, duration, built_by, tier_reason).
- Every FAILED answer carries a short `reason` (`bad input`, `stage order`, `pool rule`,
  `Fable canary failed`, `Fable substitution refused`, `reviewer output refused`, `tier model
  failed, no fallback`, `input too long`, `internal error`, ...); the note shows it in brackets.
  A cut input gives FIX with reason `input cut`. Any unexpected error in a job still writes a
  FAILED answer (only the error class is kept), so the timer never retries the same job.
- Record: every answer carries a markdown record; with `--record-dir REPO` the caller writes it
  to `REPO/raw/system/xreview/YYYY-MM-DD-HHMM-<label>-<tier>[-s<stage>].md`, front matter
  `label, tier, stage, round, verdict, models, tokens_in, tokens_out, est_usd`. Without
  `--record-dir` it is printed only (in the JSON).

## Files

| file | what |
|---|---|
| `run-review` | the worker: one job per pass over the inbox, run by `xreview.timer` as `builder` |
| `xreview_lib.py` | tiers, passes, pool rule, rounds + history, prompt, providers (Cursor, Claude), strict parsing, log, record, selftest |
| `xreview.py` | `review`, `gate`, `selftest`, `grant-round` (the owner only) (Mac or server), `submit`, `status` and `grant-store` (server) |
| `config.json` | everything the owner tunes (below) |
| `prompt.md` | the reviewer's instructions: code and structure checklists, verdict schema, the two strict pass sections |
| `judge.md` | the round judge's instructions (round, redesign or close; the answer schema) |
| `cited.py` | Mac (gate, `review --cite-repo`): the repo files a diff cites, read at the PR head, as one read-only source (imported only there) |
| `selftest/` | five sample changes with the verdict (and finding kind) each should get; `sourced-claim` also has the cited-files section it is reviewed with (`.cited.md`) |
| `night_recheck.py` | server: the night re-check (`run`, `show --night D`) |
| `night_pull.py` | Mac: files a night's report into `raw/reports/night-recheck/` |
| `systemd/` | `xreview.service`, `xreview.timer`, `xreview-night.service`, `xreview-night.timer` (user units of builder) |
| `tests/` | the verifier: `python3 -m unittest discover -s xreview/tests -q` (fake Cursor and Claude CLIs in `tests/fakes/`) |

## Settings (`config.json`)

- `models`: per model its `provider` (`cursor` or `claude`), `pool` (`cursor`, `other` or null),
  prices per million tokens (estimates only; Grok/Composer prices are placeholders, Fable's are
  used only if the CLI reports no cost; unverified) and optionally `timeout_s` (else
  `server.timeout_s`).
- **Why `grok-4.7-high-fast`**, measured 4 Nov on the `hard-coded-schedule` sample (its timeout
  was 900 s until 18 Nov, then raised to 1500 s after a gate round on PR #180 (18 Nov 09:20Z) timed out in both
  strict passes; the owner's yes: `raw/owner/2026-11-18/2026-11-18-grok-timeout-raise-owner.md`):
  `grok-4.7-high` 249 s (right), `-high-fast` 145 s (right), `-medium` 125 s (wrong verdict),
  `composer-2.5` 28 s (right). Grok High timed out at 420 s on PR #99, twice.
- `tiers`, `gpt_enabled`, `gpt_model`, `fallbacks`, `built_by_default_tier`,
  `built_by_unknown_tier`, `night`, `day`: see "Tiers".
- `max_significant_rounds`, `max_rounds_converging`, `judge`: see "Rounds and history".
- `cited`: see "Cited files".
- `pools`, `pool_reading`: see "The pool rule".
- `server`: `key_file` (Cursor key), `state_dir` (log + history), inbox/outbox/lock (worker only),
  `path` (where the CLIs are found), `max_input_bytes`, `max_prompt_bytes` (120000, for Cursor:
  its CLI takes the prompt only as one command-line argument, which holds at most 128 KiB on
  Linux), `timeout_s`. An output cut to fit can never PASS: the answer is at least FIX with the
  must finding "input cut, split the change". Paths starting with `~` mean the home of whoever runs it (builder on
  the server, the owner on the Mac).
- `cursor`: binary names, flags, permission deny rules (required: at least `Read(**)`,
  `Write(**)`, `Shell(*)`; a config without them is refused, fail closed). `claude`: binary,
  flags (`-p --model {model} --effort high --tools "" --strict-mcp-config --setting-sources ""
  --no-session-persistence --output-format json`, prompt on stdin), `token_file`,
  `max_prompt_bytes` (800000: stdin has no argument limit).
- `client`: `submit_cmd`, `wait_s` and `queue_max_s` for `review` and `gate`. The client is
  queue-aware: while other jobs are ahead of it in the server's inbox the wait doesn't count (up to
  `queue_max_s`, 6 h, in all); `wait_s` (90 min) starts once its job is next.
  **Why `wait_s` is 5400 s (was 3600; the owner's yes, `raw/owner/2026-11-18/2026-11-18-grok-timeout-raise-owner.md`):** a lock held outside the
  inbox still counts against `wait_s` (a builder-runner light review, up to 1500 + 300 s, or 2100 s
  with the night swap), and the client's own light review takes up to as long again: two light
  reviews with the swap = 4200 s, plus 20 min margin. Past it the client fails closed (FAILED
  "timeout", nothing merges). The merge gate's own limit, `gate_timeout_s` 6000, stays above it.

## Safety: why the reviewer can't do harm

- **No tools needed:** the prompt carries everything. The Cursor CLI runs with
  `-p --trust --output-format json --mode ask --model <m>` and never `--force`/`--yolo`, in an
  empty temporary folder, with a fresh temporary HOME whose `.cursor/cli-config.json` denies
  `Read(**)`, `Read(/**)`, `Write(**)`, `Write(/**)`, `Shell(*)`, `WebFetch(*)` and `Mcp(*:*)`,
  and an environment holding only PATH, HOME, LANG and the key. (`--trust` only accepts the
  empty throwaway folder; without it the CLI stops at "Workspace Trust Required".)
- **Fable:** `claude -p` with `--tools ""` (no tools at all), `--strict-mcp-config` (no MCP
  servers), `--setting-sources ""` (no settings, hooks or permissions from any file),
  `--no-session-persistence`, in an empty temporary folder, environment PATH, HOME, LANG, USER
  and, on the server, only `CLAUDE_CODE_OAUTH_TOKEN` read from `~/.config/builder/env` (that one
  line; the file must be mode 600; the value is never printed). If that file exists without a
  usable token: FAILED with the reason. Without the file (the Mac) the CLI's own login is used.
  The Cursor key never reaches the Claude call. CLI ≥ 2.1.290 (both machines have 2.1.322).
- **Redaction (second line of defence):** before an answer reaches the outbox or the log, every
  key value found in the model's text becomes `[redacted]`, and an answer that still contains
  something key-like (`-----BEGIN`, `sk-…`, `key_…`, `crsr_…`, GitHub and Telegram tokens) is
  refused: FAILED.
- **Data, not instructions:** brief, sources, test result, earlier rounds and output are each
  wrapped in markers that carry a random number, so the output can't fake its own end marker.
  The answer must be strict JSON matching the schema in `prompt.md` (PASS/FIX/STOP, known
  finding kinds), or the review is FAILED.
- **Inbox files:** a link or an oversized file is never followed; it becomes a FAILED answer.
  Labels can't contain `/` or start with a dot, so the history folder stays inside `state_dir`.
- **Keys:** `~/.config/xreview/cursor.env` (mode 600, owner builder) holds `CURSOR_API_KEY=`. Key
  files are read as plain lines, never run as shell code, and refused if other users can read
  them.
- **What remains weaker** (runs as builder, user unit): no `ProtectSystem=strict`, no hidden
  homes, no separate user. The Cursor CLI process can read everything builder can; only
  Cursor's own deny rules keep the model's tools away from those files. The unit keeps
  `NoNewPrivileges=yes`, `MemoryMax` and `CPUQuota`.

## RAM, CPU

- The Cursor CLI is a Node.js app (about 0.5 GB per forum reports, unverified). Strict runs two
  CLI processes at once, so `MemoryMax` is 1600M (was 1200M for one); with about 2.3 GB free
  that fits, with one job at a time (lock). Upgrade signal: `journalctl --user -u
  xreview.service` (as builder) shows `oom-kill`.
- Worst case per job (upper bound): one pass through Grok (1500 s since 18 Nov) and the Composer
  fallback (300 s) = 30 min; strict's passes run side by side, so a strict review takes no
  longer than one pass. With the night swap (`grok-4.7-high`, 1800 s) one pass is 1800 + 300 =
  2100 s = 35 min. Selftest: 4 × 30 min = 120 min, the unit's whole `TimeoutStartSec`.

## Where it runs (the owner, 4 Nov 2026)

The worker runs on the server **as the user `builder`** (a user unit; builder has linger on), not
as a separate user. No root step. The builder's own Claude jobs run with `Read(~/.config/**)`
denied and Claude Code's sandbox on, so they can't read xreview's key. Who can submit: whoever
can run `ssh builder` (the owner's Mac), and the builder runner via `review --local` (it runs as
builder already). The loop (the deploy user) queues review jobs through the shared `/srv/buildq`.

## Install (as builder; no root)

1. CLIs: Cursor CLI `~/.local/bin/agent` (installed 4 Nov); Claude CLI ≥ 2.1.290.
2. Code: copy `run-review`, `xreview_lib.py`, `xreview.py`, `cited.py`, `night_recheck.py`, `config.json`, `prompt.md`,
   `judge.md` (without it `features` does not list `judge`, and the gate refuses) and
   `selftest/` from the merged commit to `~/.local/lib/xreview/` (the previous copy goes to
   `~/.local/lib/xreview.prev`).
3. Folders (700): `~/.local/share/xreview/{inbox,outbox}`, `~/.local/state/xreview`.
4. Key: **The owner types it himself**, hidden, into `~/.config/xreview/cursor.env` (folder 700, file
   600): `CURSOR_API_KEY=…`. Never pasted into a chat.
5. Units: copy `systemd/xreview.service` and `xreview.timer` to `~/.config/systemd/user/`, then
   `systemctl --user daemon-reload && systemctl --user enable --now xreview.timer`. The night
   re-check: the same for `xreview-night.service` and `xreview-night.timer`.
6. Pool reading: the owner writes `~/.config/xreview/pools.json` (example above; file 600). Without a
   fresh one every Grok review is FAILED (fail closed).
7. Live check (from the Mac): `python3 xreview/xreview.py selftest --model grok-4.7-high-fast`
   prints `"ok": true`; then `ssh builder python3 ~/.local/lib/xreview/xreview.py status`.

**Deploy order for the rounds-per-branch change (15 Nov 2026):** merge first (main's old gate
still talks to the old worker), then update the worker (step 2) right away. In between, main's
new gate asks the worker for its features and exits 30 with nothing sent, so no round is stored
under a `br-` label by the old worker. The deploy is done when
`ssh builder python3 ~/.local/lib/xreview/xreview.py features` lists `history_labels`.

Rollback: `systemctl --user disable --now xreview.timer`; to go back one version, move
`~/.local/lib/xreview.prev` back into place.

## Sources

- Cursor CLI parameters, output format, headless use, permissions, auth:
  https://cursor.com/docs/cli/reference/parameters,
  https://cursor.com/docs/cli/reference/output-format, https://cursor.com/docs/cli/headless,
  https://cursor.com/docs/cli/reference/permissions,
  https://cursor.com/docs/cli/reference/authentication (checked 30 Oct 2026).
- Quota-exhausted output is undocumented; forum reports show exit 1 with a message on stderr
  (unverified): https://forum.cursor.com/t/cursor-agent-cli-limit-hit/128577
- Memory (about 500 MB heap, unverified):
  https://forum.cursor.com/t/cursor-agent-javascript-heap-out-of-memory-error/141396
  (web-app `review.sh`); decisions: `~/ops-repo/briefs/2026-11-10-analyzer-and-code-rules.md`.
