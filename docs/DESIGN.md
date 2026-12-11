# OpenShiv: design (v0.2, 2026-12-10)

OpenShiv is a reusable multi-agent setup: agents that build are separate from agents that check,
every agent is observable (tokens, time, files, tests, evals), and agent definitions improve only
through measured evaluation. The framework knows nothing about any one project. Each project plugs
in through an adapter that lives in that project's own workspace, never in this repo
(contract: docs/ADAPTERS.md).

Owner decisions (2026-12-10): Claude Code native runtime first; local web monitor on the Mac, also
reachable from the Claude desktop app; this repo is a separate git repo for the framework only;
agents run autonomously within budgets (outward actions still need the owner's yes); Codex is the
independent tester and a Claude agent the validator.

## 0. Workspaces: framework vs projects vs runtime

| Place | Holds | In this git repo? |
|---|---|---|
| this repo (`SHIV/`) | framework code, generic role definitions, generic docs, tests with synthetic data | yes |
| `$SHIV_HOME` (default `~/.shiv/`) | telemetry DB, run records, logs, local config (incl. the commit denylist) | no |
| project workspace (any folder outside this repo, e.g. a team coordinator or a project repo) | adapters, eval cases, fixtures, task files, reviews, anything naming a project, chip, person or host | no |

| named sources (`sources` in `$SHIV_HOME/config.json`: Codex files, Claude files, the shared Codex/Claude workspace) | read when a task needs them; writes only where the source's owner allows (e.g. receipts in the shared workspace) | no |

The repo lives on its own (`~/SHIV`), outside every project and shared workspace.
Rules: the framework reads a project workspace or named source through a path given at run time; it never copies
project files into the repo. A pre-commit guard (`scripts/check_clean.py`) blocks commits that add
runtime data or match the local denylist kept in `$SHIV_HOME/denylist.txt` (the list itself stays
out of the repo). Nothing is pushed without the owner's yes.

## 1. Roles

| Agent | Kind | Job | Never |
|---|---|---|---|
| shiv-orchestrator | Claude Code main session (L0) | plans, validates and launches tasks, integrates, monitors, tunes | judges its own work |
| shiv-architect | lead | design options, interfaces, decision records, failure modes | writes production code |
| shiv-coder | lead; may request specialists (logic, interfaces, integration) | implements in an assigned worktree (Claude edits it; Codex returns a patch the runner applies with `codex-patch`); writes its own unit tests | edits the acceptance suite that judges it |
| shiv-tester | Codex (read-only `codex exec`), from the agreed spec and interfaces | writes the acceptance suite before seeing coder tests or fixes | edits code |
| shiv-validator | Claude, fresh context | checks claims, docs and results against primary evidence | changes what it validates |
| shiv-evaluator | lead | runs eval harnesses on held-out cases | tunes on the held-out set |

Start each task with one coder; add specialists only when the work splits cleanly enough to pay
for the coordination.

## 2. Delegation and orchestration
- **Child-task requests.** Claude Code subagents cannot start subagents, so a lead does not spawn
  directly: it returns child-task requests (scope, dependencies, budget, expected output). The
  orchestrator validates each request (scope inside the parent's, budget inside the parent's
  remaining budget, depth) and launches it through the native runtime (Agent tool or a Workflow
  script). The run record keeps who requested each task and what actually ran.
- **Org tree** (docs/ORG.md): Shiv is the CEO (depth 0); directors own one function each
  (depth 1); managers (2) and engineers (3) stay inside their director's function. Cap: depth 3,
  at most 5 direct reports per parent. The tree is the logical reporting line; launches are made
  by the runner on request, so the runtime launch tree is flat.
- **State machine, not an LLM, decides flow:** plan → build → independent test → validate →
  evaluate → integrate. Integration requires recorded checker results; no agent passes its own work.
- **Independence at the artifact boundary:** the tester gets the spec and interfaces only; its
  suite is frozen (hash recorded) before any coder test or fix is shown to it, and it sits outside
  the coder's writable paths. Read-only `codex exec` returns the suite as text/patch; the runner
  writes it and runs it against a pinned commit with no ambient credentials and no network unless
  the task authorizes it. The validator gets a fresh context and the primary evidence. Evaluator
  references never enter builder or tuner contexts.
- **Agreement and approval:** every task ends with a Claude–Codex agreement record
  (`agree / partly / object` per point, in the task's project workspace). A disagreement still open
  after the time box goes to the owner with both positions. Hardware, external runs, pushes, merge
  requests and messages always need the owner's separate yes; agreement never replaces it.
- **Budgets** per run and aggregate across children, retries and concurrent work (tokens and wall
  clock). Exceeding a budget stops the run and its child processes; cancellation is verified, and
  any overrun the runtime allows is recorded.

## 3. Run record and telemetry
One record per agent run feeds the monitor, budget enforcement and evals.
- **Runner events** (authoritative for flow): task requested / launched / finished, gate results,
  test and validation outcomes, budget stops. Written by the orchestrator's runner to
  `$SHIV_HOME`.
- **Transcript enrichment** (observed, not verified): Claude Code transcripts in
  `~/.claude/projects/<project>/<session>.jsonl` and `<session>/subagents/agent-<id>.jsonl` +
  `.meta.json` give role, parent tool-use id, model, timestamps, token usage and tool calls. Tool
  inputs show the paths an agent asked to read or write; shell commands can touch files the record
  cannot see. The monitor labels these "observed" and shows verified changes (git diff) separately.
- **Stored fields are an allowlist**: ids, links, role, task description, model, times, token
  totals, tool counts, file paths. No prompts, tool outputs or message text. All content is rendered
  as text, never as HTML.
- Ingestion is incremental (size + mtime today; a durable read offset per file before runner
  events are added, so restarts don't duplicate events).
- Token fields are checked against sample transcripts of the installed Claude Code version before
  they are used for budgets.

**Storage.** One SQLite file (`$SHIV_HOME/shiv.db`, mode 600): agents (telemetry), runs, tasks,
gates, events (append-only). It suits one owner on one Mac: no server to run, standard library,
transactions for atomic budget reservation. Move to a server database (e.g. PostgreSQL) only when
several machines or people write run records at once; the store module is the only code to change.

**Budget enforcement, stated plainly.** Enforced: reservation at task admission (atomic), hard
wall-clock kill of runner subprocesses (Codex, tests) with a check that the process group is gone,
and no new launches once observed usage passes the run limit. Observed only: Claude subagent tokens
(read from transcripts after the fact; the runtime has no per-agent hard limit).

## 4. Monitor
Local web app bound to 127.0.0.1: a Python standard-library server and a React page whose built
files are committed, so running it needs Python only. The Org view is a live org chart of Shiv's own
org: each agent's status, live work and who signed off its work. The server pushes a change signal
(Server-Sent Events) when the records change, and the page fetches only then. Other views: per-agent
tokens, time, model, tools and files; runs with gates and budgets; evals; owner control. The same
data is offered to the Claude desktop app through a local read-only MCP
server (`shiv.mcp_server`). The monitor itself sends nothing off the Mac; model calls made by the
agents follow their own data path.

## 5. Evaluation
One engine-agnostic harness: input = a task or evidence folder from a project workspace; output = a
normalised result scored against references; metrics with denominators. Each role is scored on its
own job: testers on known-defect catch rate, validators on catching unsupported claims, coders on
acceptance pass rate, cost and time per accepted result. Development cases are used for tuning; a
separate promotion set decides whether a change ships.

## 6. Self-tuning
A definition change is a versioned candidate: baseline, then the candidate on development cases; the
promotion set must not regress. Every change is logged with its evidence and can be rolled back.

Before any promotion relies on eval numbers (agreed with Codex, Phase 3 review):
- a private promotion set with pass controls (clean candidates, expected verdict "pass") as well as
  fail cases, varied defect types and claim order, and enough independent cases for the decision;
- recall, false alarms, unanswered claims and verdict scored separately;
- a fresh baseline of the current definition after the isolation and grading fixes; the first two
  trial results are marked historical;
- challengers compared on the same cases and the same mutation sets;
- promotion thresholds and limits on reusing the promotion set fixed before tuning starts;
- results compared only within one case revision. A key fixed after a result keeps the old score
  as recorded and counts only for later trials (Phase 3 review, round 2);
- an incomplete answer (a claim left unanswered) gets no verdict credit;
- an enforced read boundary for the agent under test. The ask rules on ~/.shiv/evals only make a
  probe visible; enforcement waits on the restricted-user decision.

## 7. Phases (status 2026-12-10)
1. Done: telemetry collector, local monitor, Claude app connector.
2. Done: two vertical slices through coder, Codex tester, fresh validator, mutation scoring,
   agreement and integration, with runner events, budgets and cancellation in the monitor.
3. Done: child-task requests checked by `validate_request`; org tree (CEO, directors, managers,
   engineers). Specialists have not been needed yet.
4. Done: eval harness with role scores and validator trials; project adapter contract
   (docs/ADAPTERS.md) with offline, replay and live stages, and the first adapter in its own
   project workspace, run end to end on that project's code. Its first real task comes from the
   project's own decisions.
5. Dev scope done: Shiv's own validator definition, install, definition-tag check, 6 dev cases
   and a dev baseline (docs/TUNING.md). Promotion is off by owner decision; when enabled, each
   decision needs 29 sealed cases.
6. Done (owner's MUST EXECUTE items, 2026-12-10): portable setup and export (docs/SETUP.md),
   engines for Claude Code, Codex and command-line models, isolation qualified by self-test (macOS;
   Linux implemented, unverified), machine-local knowledge pack, task worktrees with a VS Code live
   view, and monitor control with a documented same-user limit.
7. Optional: Agent SDK runtime, if Claude Code limits block real needs.
