# Tuning agent definitions (Phase 5 design, agreed with Codex for development trials)

An agent definition changes only when a challenger beats the current definition (the champion) on
sealed cases, under a rule fixed before the experiment starts. Every promotion is one recorded,
recoverable transaction.

**Status: development trials only. Promotion stays disabled** until three things hold: the
promotion keys are out of the tuner's reach, the evidence standard is set by the owner, and
activation and rollback have been tested across an interruption.

**Owner decisions (2026-12-10):**
- Evidence standard: at most a 10% one-sided 95% bound on the per-case regression rate, so each
  promotion decision needs 29 sealed cases with zero paired regressions (one trial per case).
- Promotion stays off for now: tuning runs on the dev set only. The key boundary is revisited
  later.

**Dev baseline (2026-12-10, shiv-validator/1, harness 92460a1, 6 cases from 4 changes):** 6 of 6
verdicts right (2 pass controls), 14 of 15 planted problems found, 0 false alarms, 0 unanswered
claims, the version tag echoed in all 6; about $0.23–0.40 and 20–40 s per headless trial. A newly
linked definition became available in a running session only after a delay; a fresh headless
session (`claude -p --agent shiv-validator`) loads it at once.

## 1. Definitions

- Shiv's own role definitions live in this repo under `roles/` (`shiv-validator.md` first, then
  `shiv-architect.md`, `shiv-coder.md` and `shiv-evaluator.md`; generic, with no project material). They are not the Claude agent org's `org-*` definitions,
  which belong to another workspace and are not tuned here.
- `python3 -m shiv.tune install` links each champion into the runtime's agent folder
  (`~/.claude/agents/` for Claude Code). The body is plain Markdown; another runtime needs its own
  install step.
- Every definition states a version tag, and the definition (never the trial packet) asks the agent
  to echo it. The scorer takes the expected tag from the definition file and marks an answer with a
  missing or different tag as from the wrong definition. This is a development check only: it does
  not show which instructions and settings the runtime used.
- A definition's version is the sha256 of its file, recorded with every trial.

## 2. Case sets

| Set | Written by | Answer keys visible to | Used for |
|---|---|---|---|
| dev | the tuner (Claude) | the tuner | baselines, failure patterns, trying challengers |
| promotion | Codex, from independent changes in this repo's history | the promotion runner only | one decision each |

- A promotion set is sealed: the agents under test get only their trial packet and repository,
  and the tuner gets only the final decision, never per-case keys, metrics or answers. This needs
  a boundary the tuner cannot cross on the same user account (the open restricted-user decision);
  until it exists, there are no promotion runs.
- Each adaptive attempt uses a fresh sealed set; a set is consumed when its evaluation starts, so an
  interrupted or failed attempt is not a free retry. Cases come from different underlying changes,
  not several mutations of one change.
- Dev cases: at least 4, with at least 1 pass control and varied claim order.
- Results compare only within one case revision (already enforced).

## 3. Decision rule (frozen per experiment)

An experiment freezes: the role, snapshots of both definitions, the model and runtime version, the
harness and scorer commit, the case revisions, the rule file's hash, and the trial slots
(case × definition × replicate). Each slot takes exactly one scored result. A retry is allowed only
for an infrastructure failure (no answer produced: crash or timeout), and every attempt is kept.
Invalid and incomplete answers count against the definition that gave them.

The challenger is promoted only if, case by case against the champion:
- every answer is valid and complete;
- it gets every verdict right that the champion got right, and every pass control right;
- it finds every planted defect the champion found;
- it raises no false alarm the champion did not;
- and it improves on something fixed in advance: a verdict the champion got wrong, a planted defect
  the champion missed, a false alarm the champion raised and it does not, or at most 0.8 × the
  champion's tokens. A cost-only promotion passes the same quality gate.

The number of cases and replicates follows from the regression risk the owner accepts (with one
trial per case, zero regressions in 8 cases still leaves about a 31% upper bound on the per-case
regression rate). Inconclusive evidence keeps the champion.

## 4. Commands

- Development: `python3 -m shiv.tune install`, plus the existing `shiv.evals trial-make` /
  `trial-score` flow on dev cases.
- Promotion (built when it is enabled): `new` registers a frozen experiment; `plan` lists open
  slots; `decide` applies the rule; `rollback` restores the recorded predecessor. Planning,
  scoring and comparison on a promotion set run in the promotion runner only. `decide` and
  `rollback` are owner decisions bound to the recorded decision's hash, and refuse a stale
  experiment whose champion has changed since registration.
- Activation and rollback are one transaction per role: a lock, a record of the previous commit and
  hash and the target, idempotent steps, a check of the installed file's hash afterwards, and a
  refusal when the file has conflicting edits.

## 5. Cost

A validator trial has cost 40k–100k tokens and 1.5–7 minutes so far. A paired 8-case promotion
evaluation is 16 trials, about 0.64–1.6M tokens and 24–112 minutes in series, before replicates.
Development and promotion budgets are set separately before launch, and experiments run only for a
reason: a failure pattern on the dev set, or a cost target.

## 6. Order

1. Write `roles/shiv-validator.md` from the trial packet's job, install it, and verify that the
   runtime loads it (version tag echoed).
2. Write 2 more dev cases (one a pass control) and run the dev baseline.
3. Owner decisions: the regression risk to accept, and the boundary that seals promotion keys.
4. Then build the promotion runner and the transaction, and before enabling promotion verify:
   loading in fresh, isolated sessions under the same role name, with referenced instructions and
   effective settings pinned; the key boundary (keys, packets, raw answers, logs, metrics, scoring
   access, and whether repository history reveals the original fix); a retry rule that separates
   verified infrastructure failures from model timeouts and incomplete output; and recovery of the
   decision, commit, runtime link and case-use state after an interruption in both directions.
