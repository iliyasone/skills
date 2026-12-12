---
name: sol-loop
description: Drive a PR to a clean review. Each round a fresh T3 Code reviewer (GPT-6.3 Astra, Opus as fallback) hunts bugs in the whole diff against the PR's pinned scope; you defend your code, fix the real findings minimally locally, and repeat until a round needs no fix, then push once and wait for CI. Use when asked to run sol-loop, "sol loop", babysit a PR, "review and fix until clean", or run a review-fix loop on the current branch.
---

# Sol Loop

You are the author and the judge; a separate model is the reviewer. Each round
a **new** reviewer reads the whole PR cold and hunts for problems inside the
PR's scope. You check each finding, fix the real ones with the smallest change
that works, argue back against the wrong ones, commit locally, and start the
next round. Stop when a round leaves nothing for you to fix, then push once and
verify CI.

The biggest risk of this loop is scope creep: every fix adds diff, the next
reviewer finds something in that diff, and the PR grows into something nobody
asked for. Two rules prevent it: the scope is written down once, before the
first round, and every reviewer judges against it; and you defend your code
instead of conceding to whatever a reviewer says.

Before starting — and after any context compaction — re-read this file in full;
do not rely on a compaction summary.

## 0. Pin the target and the scope

- Target = the PR number the user gave, or the PR of the current branch
  (`gh pr view --json number,title,body,baseRefName,headRefName,url,mergeable`);
  its `baseRefName` is the base. With no PR, review the current branch against
  the base branch the repo's AGENTS.md / CLAUDE.md names.
- **One piece of work is one target, however many PRs carry it.** A change
  split across repos (a backend PR and the frontend PR that shows it) is
  reviewed as a whole: one scope, one reviewer per round who gets the diff of
  every PR and judges them together, including how the two sides fit (fields,
  statuses and endpoints one side sends and the other reads, and what happens
  while only one side is deployed). Never run a separate loop per PR. The
  steps below apply to each PR of the target: every branch is checked out
  clean, every repo runs its local checks, a fix goes into the PR whose code is
  wrong, a fix in any repo means the next round reviews all of them, and at the
  end every changed PR is pushed and gets the same stamp. `clientRequestId` names the first PR.
- Check out the head branch; the working tree must be clean and up to date with
  the remote (`git pull --ff-only`).
- The branch must merge cleanly into the base. If it conflicts, rebase or merge
  the base in first and resolve; reviewing code that won't merge wastes a round.
- Find how the repo checks itself (lint, types, tests) in AGENTS.md / CLAUDE.md /
  CI config. Run these after every round of fixes.
- **Write the scope**, from the PR title, body, linked issue and the diff
  itself, and keep it unchanged for the whole loop:
  - the problem the PR solves, in one to three sentences;
  - the behaviour it changes, and the files or modules it is meant to touch;
  - non-goals: nearby things the PR deliberately leaves alone.

  The scope is the problem, not a file list: a fix for an in-scope bug may
  touch a file the scope doesn't name.
- Record the starting point: the head SHA (`<start-sha>`) and `git diff --shortstat origin/<base>...HEAD`.
  Step 5 uses `<start-sha>` to show how much `sol-loop` changed each surface of the PR.

## 1. Review round

Start a fresh reviewer every round; never reuse the previous one or tell it
what earlier reviewers said beyond the pushback list below.

Reviewers run as T3 Code delegated tasks (`delegate_task` from the `t3-code`
MCP server), never as the agent's own native sub-agents: only T3 applies the
model and reasoning options.

**Reviewer: GPT-6.3 Astra on high reasoning.** Each round is a new call:

```json
{
  "title": "sol-loop #<PR> round <N>",
  "role": "review",
  "mode": "wait",
  "timeoutMs": 45000,
  "clientRequestId": "sol-loop-<repo>-<PR>-round-<N>",
  "target": {
    "providerInstanceId": "codex",
    "model": "gpt-6.3-astra",
    "options": { "reasoningEffort": "high" }
  },
  "task": "<the reviewer prompt below>"
}
```

- The review is the result's `summary`.
- The result's `providerInstanceId`, `model` and `options` are the proof of
  which model and effort actually ran; the stamp in step 5 relies on them. If
  they differ from the request, say so in the report.
- `timeoutMs` (capped at 45 s by `delegate_task`) is only how long this call
  waits; it doesn't stop the review. If the review is still running, follow the
  call's `next` instruction: when told to end your turn and wait for wakeup, end
  it silently with no text (never post `"Waiting for…"` or `"…"` between rounds);
  when no `next` is given, wait with `t3_thread_wait` inside the turn and read
  the result via `task_status`.
- Start the next round with a new `delegate_task` call and a new
  `clientRequestId`, never by messaging the previous reviewer's thread.
- A large diff is fine: the model has a context window of about a million
  tokens.

A failure is a rejected call or a task that ends with a provider error instead
of a review. Retry once with `-retry` appended to the `clientRequestId`.

**Fallback: Claude Opus 5.5 on high**, when the retry fails too or the Codex
provider or the model is missing from `orchestrator_capabilities`: the same
call with a Claude provider instance that lists `claude-opus-5-5` (prefer the
one this thread runs on), `"model": "claude-opus-5-5"`,
`"options": { "effort": "high" }`. Say in the report which rounds used the
fallback and why. Every round tries GPT-6.3 Astra first.

This reviewer is the only one: don't also request `@codex`, CodeRabbit or other
review bots on the PR unless the user asks.

The reviewer prompt must be self-contained:

- **The scope** from step 0, verbatim, marked as the yardstick for the review.
- **The diff, whole, pasted into the prompt:** `git diff origin/<base>...HEAD`
  and `git log origin/<base>..HEAD --oneline`. The reviewer may read other
  files in the repo for context.
  Every round reviews the whole PR, not just the latest fixes: a fix can break
  something it touches.
- **What the PR is for and its business context:** its title and body, any
  linked issue (fetch it with `gh`), and the operational invariants of the flow
  it touches (shared accounts or balances across stacks, humans acting on the
  same external account, external API quirks, money/limit rules).
- **The repo's rules:** the paths of AGENTS.md / CLAUDE.md files that apply to
  the changed files.
- **The brief:** hunt for problems inside the scope that would bite someone
  after merge, in this order:
  1. Business bugs and system invariants: money paid twice, stuck, or lost;
     wrong amounts; wrong state or status transitions; shared accounts or
     balances modified concurrently by other stacks or humans; fallback paths
     where fees, limits, or rules change; infinite waits with no escape hatch;
     an operator or customer told something untrue; docs or UI promising
     behaviour the code doesn't have.
  2. Technical bugs: races and double processing, retries that aren't
     idempotent, failure points with no handling (external API down, timeout,
     partial send), data, migration and cache mistakes, security and leaked
     secrets.
  3. The PR body or docs not matching what the code does; a rule from the
     repo's AGENTS.md broken.
  4. Tests that don't test what they claim, or a fixed bug with no test.
- **Severity for every finding:**
  - `blocker`: merging this causes the harm above.
  - `should`: a real defect in the PR's own lines, but not harmful on its own.
  - `nit`: small and optional.
- **For every finding:** `file:line`, severity, what goes wrong, a concrete
  scenario (inputs/state → wrong outcome), and the smallest fix. Skip what the
  linter enforces and taste the repo doesn't settle.
- **Out of scope goes to its own list.** A problem that exists outside the
  scope (code the PR doesn't touch, a bug that was there before and the PR
  doesn't make worse, a refactor or feature idea) goes under "Out of scope",
  one line each. It never blocks approval — **except** do not silently assume
  pre-existing lines in the same flow are intentional: if surrounding lines in
  the flow this PR modifies have a live money-loss, stuck-funds, or deadlock
  bug, call it out prominently at the top of "Out of scope" so the author fixes
  it or escalates it immediately.
- **Verdict at the end:** `APPROVE` when no `blocker` or `should` remains, else
  `REQUEST_CHANGES`. Approving with zero findings is a valid answer; say so to
  the reviewer, so it doesn't invent problems to fill the list.
- **From round 2 on:** every finding you pushed back on in any earlier round,
  each with your argument. The reviewer accepts the argument or answers it with a new one;
  repeating the finding without a new argument doesn't count.
- **A full reviewer, with every tool the author has.** It doesn't stop at the
  diff: it reads the surrounding code, runs tests, spins up a disposable local
  or test database/server if needed, exercises real requests and UI flows,
  takes screenshots (e.g. via Playwright) to inspect visual changes, reads
  logs, queries production databases read-only, and calls live APIs with
  read-only requests, using the repo's skills and the access described in
  AGENTS.md. It uses them to check whether an edge case actually happens and
  whether a claim in the PR is true — especially before raising a finding about
  historical/legacy rows, migrations, or old data shapes (never file
  `blocker`/`should` for data states with 0 matching production rows) — and
  stops/removes any temporary server, container, or scratch DB it started before
  finishing. Anything it can't
  settle goes into a **Questions** list: a question for the author, or one the
  author should take to the user.
- **No persistent side effects:** do not edit repository files, commit, comment
  on the PR, write to production databases or mutating production APIs, deploy,
  or message anyone. Disposable test databases, local dev servers, and scratch
  screenshots for verification are allowed and encouraged.

## 2. Judge and defend

You wrote this PR and know why it is the way it is. Check every finding against
the code yourself; reviewers are wrong often enough. Conceding to a wrong
finding to keep the peace is the main way PRs bloat, so argue firmly whenever
the code is right: cite the line, the test, or the constraint that makes the
finding wrong. Put each finding into exactly one bucket:

- **Fix**: real and inside the scope. Make the smallest change that removes the
  problem; no surrounding cleanup, no new abstraction, no unrelated test churn.
- **Push back**: wrong, already handled, taste, or an edge case that needs an
  unlikely chain of events and would need a new mechanism to cover. **Apply
  these three rules to every finding before writing code:**
  1. Write one sentence on what goes wrong for a real person and how often. A
     finding that needs a rare setup — or historical/legacy data with 0 matching
     rows in prod (check the DB first) — is low priority: push back, don't fix it.
  2. Stop when nothing new is above low priority. The reviewer's severity label
     (`blocker`/`should`) does not count — judge real-world impact and
     frequency yourself (especially in fintech, where every PR touches money).
  3. If the same area gets flagged two rounds in a row, stop patching it: cut
     it, simplify it once, or ask the owner.
  Chasing `APPROVE` by accepting every finding is a failure mode. Write the
  argument; it goes into the next round's prompt and the final report.
- **Out of scope**: real, but outside the scope from step 0. Don't fix it; list
  it as a follow-up in the report.
- **Ask the user**: rare. Only when fixing would change what the product does. Collect these and
  ask once, at the end of the round, with the AskUserQuestion tool when
  available (as plain text in the final report if the loop has ended). Show
  both sides in two or three lines each. Don't hold the other fixes for the
  answer.

Answer every question in the reviewer's **Questions** list: in the next round's
prompt next to the pushback, or with the user when only they know the answer.

A reviewer that answers your pushback with a new argument you can't refute has
shown the finding is real: move it to Fix (or Ask the user, if fixing changes
what the product does).

Nits: fix the ones that sit on lines the PR already changes and take a minute;
drop the rest without listing them in the report.

From round 3 onward, or once the diff has grown >30% over the starting size from
step 0, default to **Push back** or **Out of scope** for scope-expanding edge
cases unless a real person hits the failure regularly. If the fixes are still
pushing the PR past its scope or the diff is growing much faster than the
problem needs, stop and tell the user rather than continuing.

For frontend/UI-only changes (especially after a `council`), 1–2 confirming
rounds are enough — do not run 5–8 review rounds polishing UI edge cases. When the
user asks to run a UI `council` and backend `sol-loop` in parallel, do not
block UI iterations waiting on cross-repo `sol-loop` rounds.

## 3. Fix locally

- Fix the accepted findings; add or adjust a test only where it would have
  caught a bug you fixed.
- Run the repo's local checks (lint, types, tests); a check your changes turned
  red is fixed before starting the next round. A check that is red on the base
  branch too is not yours; mention it in the report.
- Commit locally (one commit per round is fine, the message says which findings
  it fixes), following the repo's commit conventions. **Do not push or wait for
  GitHub CI between rounds** — save the push and CI wait for step 5 so rounds
  don't burn minutes waiting on intermediate runs.
- Do not touch the PR title. Keep track of any changes that need a PR
  description update in step 5.

## 4. Loop or stop

**Report only once, after the final cycle.** Never send per-round status updates
to the user between rounds ("round 3 found 2 issues, running round 4", "waiting
for round 8 review", "CI is still running"); keep fixing and looping silently
until the loop stops, unless a finding explicitly requires the user's product
decision.

Your buckets drive the loop, not the reviewer's verdict alone:

- You fixed a `blocker` or `should` this round → back to step 1 with a new
  reviewer.
- Nothing to fix → done. That covers `APPROVE`, and also `REQUEST_CHANGES`
  where every open item is pushed back, out of scope, or waiting on the user.
- **Round 3 is a checkpoint.** The round budget exists so that you dare to say
  no to a reviewer, never so that code goes unreviewed. Most PRs should finish
  in 1–3 rounds; never run rounds 4–6 chasing formal/theoretical edge cases
  with zero real-world incidence. At round 3, ask whether the loop is
  converging: reviewers still finding real `blocker`/`should` bugs → continue;
  formal edge cases, nitpicks, repeats or scope creep → push back and stop.
- **No agreement after 10 rounds → go back to the user.** This is the most
  important rule of the loop. Stop and tell the user plainly that you can't
  reach agreement with the reviewers: what they keep raising, why you think
  the code is right (or that the findings are nitpicks), and what you need
  from the user to finish. Don't merge, and don't call the PR clean.
- During a live incident, if the user asks to deploy the fix first, deploy, then
  review; never hold an outage fix behind review rounds.

### The PR changed after the last round

Every round reviews the whole PR, all its commits against the base. If
anything was committed or pushed after the last round, other than that round's
nit fixes, the PR as it stands has not been reviewed: run another round on the
whole PR before calling it clean or merging it. That holds however many rounds
the PR already had. Writing a commit into a "not seen by a reviewer" list does
not review it.

Before merging, also read the PR's unanswered review comments (bots and
people: `gh api repos/<owner>/<repo>/pulls/<n>/comments`). Judge each like a
finding from step 2 and answer it on the PR.

## 5. Push, check CI, stamp the PR and report

When the loop ends:

- Push the local commits once (skip push, `gh pr checks`, and stamping if there
  is no PR yet).
- Remember: a GitHub review bot (`@codex`, CodeRabbit) never substitutes for a
  confirming `sol-loop` round after fixes.
- Wait for CI on the pushed commit: if your harness provides a PR watcher tool
  (such as `watch_pull_request`), watch the PR and end your turn silently with
  zero text (never post `"Жду CI…"` or `"Перезапустил lint…"` until checks
  finish); otherwise wait in the
  foreground with `gh pr checks <n> --watch --fail-fast` (don't write your own
  polling loop or leave a background watcher). If a CI job fails or is
  `cancelled` (e.g. hit a timeout), read its logs to see where it stopped before
  rerunning — never blindly rerun a hung job. If CI catches a real
  failure your changes caused, fix it, run local checks, and if behaviour code
  changed run one confirming review round before the final push. Once `APPROVE` and
  green CI are reached, do not push extra cosmetic/style commits (such as import
  reordering) that reset CI.
- Update the PR description when the fixes changed what it claims, and place a
  compact `sol-loop` table near the **top** of its description: directly below
  any author signature alert and `council` table if present, otherwise at the
  very top. Keep the skill name `` `sol-loop` `` as the first column header;
  include 14×14 lab icons (plain `<img>`, never `<picture>`) placed **after** the
  model name (never at the start of a cell, where GitHub Mobile stretches
  leading images full-width) when used by the repo/global PR header rules:

```markdown
| `sol-loop` | Rounds | Verdict |
| --- | :---: | --- |
| <model> (<effort>) <lab-icon> | <N> | <verdict> |
```

- Keep the `sol-loop` and `Diff` header tables in English on every PR, even
  when the PR body is in another language.
- **Verdict must state the reviewer's final approval explicitly:**
  - `✅ **Approved**` when the last reviewer said `APPROVE` on the final pushed head.
  - `❌ **Not approved** — pushed back: <short reason/open items>` when the last
    reviewer said `REQUEST_CHANGES` (or the final fix was not re-reviewed) and
    you closed the loop over its findings.
  - `❌ **Not approved** — no agreement after 10 rounds: <short open items>` when
    you went back to the user.
- `<model>`: one row per reviewer model that ran rounds (e.g. `GPT-6.3 Astra`,
  `Claude Opus 5.5`), with its round count.
- Include `(<effort>)` only when the task result's `options` confirmed it;
  otherwise drop it.
- Replace an earlier `sol-loop` / `babysit-pr` table or legacy `Reviewed with`
  line instead of adding a second one.
- **Show what `sol-loop` added in the PR's `Diff` table:** directly below the
  `sol-loop` table, update the PR's 4-surface `Diff` table (or insert it if
  missing) with a `` `sol-loop` `` delta row comparing `origin/<base>...<start-sha>`
  from step 0 against `origin/<base>...HEAD` (using `—` when a surface did not
  change):

```markdown
| Diff | Code | Tests | Config | Docs |
| --- | :---: | :---: | :---: | :---: |
| Total | `+550/−12` | `+562` | — | `+43/−2` |
| `sol-loop` | `+52` (+10%) | `+97` (+21%) | — | `+3` (+7%) |
```

  Generate it with `python3 ~/.agents/bin/pr-diff-table.py origin/<base> --before <start-sha>`
  when that helper is installed; otherwise compute the four-surface delta from
  `git diff`. Replace an earlier `Diff` table instead of adding a second one.

Then report to the user **leading with the deliverable** (PR URLs, what
changed, rollout/migration plan and downtime if relevant, and what waits on
their decision — never open with review-round play-by-play). When `sol-loop`
passed cleanly, one short line (or just the PR's `sol-loop` table) is enough.
Include detailed round findings, pushbacks, and out-of-scope follow-ups only
when you pushed back, stopped without agreement, or need a decision from the
user.
