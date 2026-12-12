# OpenShiv

OpenShiv turns Claude Code into a small, supervised software team. One Claude Code session,
Shiv, plans the work and hands it to separate agents that design, build, test and check it. The
agents that build never judge their own work: Codex writes the acceptance tests from the spec, and a
fresh Claude agent checks every claim against the evidence. Each agent's tokens, time, files and
test results are recorded. Agent instructions are versioned files, compared in measured trials;
today these are development trials only, and replacing a role's definition is switched off.

OpenShiv is a framework only. It knows nothing about any one project: a project plugs in through one
adapter file kept in that project's own workspace.

## What it gives you

- **Builders separate from checkers.** The tester (Codex) writes the acceptance suite from the spec
  and interfaces only, and the suite is frozen by hash before any coder test or fix is shown to it.
  The validator starts with a fresh context and checks claims against primary evidence.
- **A fixed workflow.** A state machine, not a model, moves each task through plan → build →
  independent test → validate → evaluate → integrate. Integration needs recorded checker results.
- **Budgets and an org tree.** Shiv is the CEO; directors own one function each, with managers and
  engineers below them (depth at most 3, at most 5 direct reports). Every run has token and
  wall-clock budgets; exceeding one stops the run and its child processes.
- **Isolation.** The commands OpenShiv runs on project code (acceptance tests, adapter stages, the
  validator's commands) run inside its sandbox (macOS `sandbox-exec`): read-only, no network unless
  a task allows it. Where the sandbox has not passed its self-test, OpenShiv refuses to run them.
  Codex runs in its own read-only sandbox.
- **Your yes for outward actions.** Pushes, messages, connector writes, installs, and bench or
  hardware commands need your approval. The optional walls enforce this in Claude Code: root-owned
  hooks in its managed settings that ask before such actions and that agents cannot change.
- **A local monitor.** A web page on `127.0.0.1`: live org chart, agents, runs, evals, and a Control
  tab for you (pause, resume, cancel, integrate).
- **Measured tuning.** A new version of a role definition is compared with the current one in
  trials under a rule frozen in advance. Today these are development trials only; replacing a
  definition is switched off ([docs/TUNING.md](docs/TUNING.md)).

## The team

| Role | Runs on | Job | Never |
|---|---|---|---|
| Shiv (orchestrator, "CEO") | the main Claude Code session | plans, launches tasks, integrates, monitors | judges its own work |
| Architect | Claude subagent | design options, interfaces, decision records | writes production code |
| Coder | Claude subagent, or Codex as a patch author | builds in an assigned worktree, with its own unit tests | edits the suite that judges it |
| Tester | Codex (read-only) | writes the acceptance suite from the spec | edits code |
| Validator | Claude, fresh context | checks claims against evidence; returns a strict verdict | changes what it checks |
| Evaluator | Claude subagent | mutation scores, role scores, cost | tunes on held-out cases |

Claude Code subagents cannot start subagents, so a lead returns child-task requests and the runner
checks each one (scope, budget, depth) before Shiv launches it. Details: [docs/DESIGN.md](docs/DESIGN.md)
and [docs/ORG.md](docs/ORG.md).

## Requirements

- **macOS.** The only verified platform. On Linux the bubblewrap backend exists, but its self-test
  fails until host Unix sockets are blocked, so OpenShiv refuses to run project code there. WSL2
  uses the Linux backend and has the same limit; native Windows has no backend.
- **Python 3.11+ and git.** Standard library only: nothing to `pip install`. The walls' hooks run
  on the system `/usr/bin/python3`.
- **Claude Code** (`claude`) to run the agents.
- **Codex CLI** (`codex`) for the tester role and independent reviews. Not needed for the
  self-check below.
- Node 20.19+ only if you change the monitor page.

## Set up

```sh
git clone https://github.com/Bhargav-git-hub/SHIV.git && cd SHIV
python3 -m shiv.setup            # safe to rerun; prints what it did and what it left alone
python3 -m shiv.verify           # end-to-end self-check on a synthetic project
```

`shiv.setup` creates `~/.shiv` (override with `$SHIV_HOME`) with a config template and an empty
commit denylist, installs the repo's pre-commit and pre-push guard hooks, runs the sandbox
self-test, and links the role definitions into Claude Code when `claude` is installed. It never
overwrites an existing file or hook without saying so. `python3 -m shiv.setup --check` only
reports.

`shiv.verify` runs every phase on a synthetic project, in a throwaway runtime: setup, the sandbox
self-test, telemetry, a full run through all stages with mutation scoring, org rules, adapter
stages, role definitions, the knowledge pack and the monitor. It takes about 10 seconds and should end with `0 failed`.
`python3 -m shiv.verify --live` checks this machine instead: its walls, knowledge pack, engine
containment, and one real validator trial through Claude Code (about $0.40).

Optional, described in [docs/SETUP.md](docs/SETUP.md):
- **Walls** (macOS, needs `sudo`): from the checkout, `sudo SHIV_REPO="$PWD" scripts/install_walls.sh`.
  It previews every change and installs only after you type `yes`. See "Walls" in
  [docs/ORG.md](docs/ORG.md).
- **Knowledge pack, session access rules and connectors**: which files agents must read, what they
  may read and write, and which work tools (chat, mail, issue trackers) they may read from. All of it
  stays in `~/.shiv`, never in the repo.

## Use it

1. **Describe your project in an adapter:** a `shiv-adapter.json` in that project's own workspace.
   Start from the example in [docs/ADAPTERS.md](docs/ADAPTERS.md#the-file). It names the repo and
   base branch, the paths agents may change, protected paths, the offline test suites, and the
   stages from saved inputs to a live run. Check it:
   ```sh
   python3 -m shiv.adapter check ~/work/example/shiv-adapter.json
   ```
2. **Open a chat with Shiv.** Shiv is a Claude Code session whose working folder is the OpenShiv
   checkout; only there does it load Shiv's rules, startup brief, permissions and sandbox.
   - *As a chat in VS Code:* Claude Code's extension (checked in version 2.1.341) runs its chats in
     the window's first folder. Open a workspace whose first folder is the OpenShiv checkout, with
     your project folders after it ([template](docs/SETUP.md#talking-to-shiv)). Every Claude Code
     chat in that window is Shiv; it works on your project folders under Shiv's own permissions and
     sandbox, since the other folders' hooks, permissions and sandbox do not load.
   - *In a terminal:* `cd SHIV && claude`.

   The first time, Claude Code asks whether to trust the folder; once Shiv's access rules have been
   applied, it lists the ones they pre-approve. `/status` shows which settings loaded; `/model`
   switches the model at any time.
3. **Give Shiv the task and the adapter**, for example:
   *"Using the adapter at ~/work/example/shiv-adapter.json, fix the date parsing bug in lib/parser
   and take it through the full workflow."* Shiv creates the run (`python3 -m shiv.runner run-new
   --title ... --adapter ...`, which prints the run id as `"run": "run-..."`), launches the roles as
   subagents, runs the independent tests and gates, and asks you before anything outward. For the
   live stage, Shiv only writes a draft; you run it.
4. **Follow the run:** `python3 -m shiv.runner list`, then `python3 -m shiv.runner show --run RUN`
   for its tasks, gates and checker results, and `python3 -m shiv.evals report` for scores.
   Optionally, start the monitor with `python3 -m shiv.monitor.server` and open the URL it prints
   (the URL carries an access token); the Control tab's sign-in code is printed once at start.

## Command reference

| Command | What it does |
|---|---|
| `python3 -m shiv.setup [--check \| export --out FILE]` | Set up this machine, report, or export a guard-checked bundle of the repo. |
| `python3 -m shiv.verify [--live]` | End-to-end self-check (see above). |
| `python3 -m shiv.monitor.server [--port 8765] [--read-only]` | Local monitor: Org, Agents, Runs, Evals and Control tabs. |
| `python3 -m shiv.runner ...` | The run record: runs, tasks, gates, budgets, Codex runs, sandboxed tests, mutation scoring, adapter stages, worktrees. |
| `python3 -m shiv.adapter check FILE` | Validate a project adapter. |
| `python3 -m shiv.telemetry.collect` | Read Claude Code transcripts into `~/.shiv/shiv.db`: metadata only, no message text. |
| `python3 -m shiv.evals roles \| report \| trial-make \| trial-run \| trial-score` | Role scores per run, and validator trials with planted defects. |
| `python3 -m shiv.tune install` | Link the role definitions into Claude Code. |
| `python3 -m shiv.tools [--function F \| --matrix]` | Tools each function may use, by host and gate. |
| `python3 -m shiv.knowledge build \| check \| brief` | The machine-local knowledge pack: index, changes, reading list. |
| `python3 -m shiv.connectors probe \| status` | Check which work-tool connectors agents can read from. |
| `python3 -m shiv.brief task \| resume` | Packet footer for a subagent; resume brief after a restart or compaction. |
| `python3 -m shiv.vscode open --run R` | Open a run's worktrees and records in VS Code. |
| `python3 -m shiv.publish sync \| status` | Mirror this repo into a second, publishable copy after the guard has checked every file, message and identity. Never pushes. |
| `python3 -m shiv.mcp_server` | The same data in the Claude desktop app (read-only MCP over stdio). |

## What it reads, writes and keeps

- **Always:** this checkout and `~/.shiv` (`$SHIV_HOME`).
- **Only what you allow, per machine:** `~/.shiv/config.json` lists the folders agents may read,
  the paths they may write (for example files shared with other models or tools) and the paths they
  may never read. These lists start empty. A project's adapter adds that project's repo, its worktree folder
  and its records folder.
- **This repo:** its tracked files are framework code, generic role definitions (`roles/`) and docs
  only; it never holds or pulls in project files. Machine-local setup files in the checkout, such as
  `.claude/settings.local.json`, are not tracked.
- **`~/.shiv`:** telemetry (metadata only, no message text), run records, logs, eval cases, local
  config, the commit denylist, and working copies made during a run, such as the frozen inputs of a
  replay stage (`~/.shiv/runs/<run>`). The knowledge pack stores paths and hashes, not file
  contents. None of this is pushed; git pushes only the guard-checked framework copy
  (`~/.shiv/publish/SHIV.git`). Separately, the engines you configure (Claude Code, Codex) receive
  the task packets and the knowledge you have cleared them for.
- **Each project's own workspace:** its adapter, task files and reviews.
- **The guard** (`scripts/check_clean.py`) blocks commits that add runtime files (`*.db`, `*.log`,
  `*.jsonl`, anything under `data/`, `runs/` or `projects/`) or a term from your local denylist
  (`~/.shiv/denylist.txt`). Setup leaves the denylist empty: add your own project and company names.
  The pre-push hook re-checks every tracked file.

## Status

- Platforms: tested on macOS only (see Requirements). Full support matrix:
  [docs/SETUP.md](docs/SETUP.md).
- What has been run: the self-check takes the whole workflow through a synthetic project. Claude
  Code runs validator trials end to end. Codex runs in its own read-only sandbox, outside OpenShiv's,
  so it gets text-only roles (the tester's suite, reviews, and patches the runner checks and
  applies); the patch path has been run once live on a synthetic project. A command-line model has
  been run with a stub only. See [docs/SETUP.md](docs/SETUP.md) for the verified configurations.
- Tuning runs development trials only. Promotion of a new role version is off until its
  preconditions are met ([docs/TUNING.md](docs/TUNING.md)).

## Documentation

| Doc | Covers |
|---|---|
| [docs/DESIGN.md](docs/DESIGN.md) | Design: workspaces, roles, orchestration, run record, monitor, evaluation, tuning |
| [docs/ORG.md](docs/ORG.md) | Org tree, rules, tools per function, gates and walls |
| [docs/SETUP.md](docs/SETUP.md) | Setup, support matrix, engines, knowledge pack, connectors |
| [docs/ADAPTERS.md](docs/ADAPTERS.md) | The project adapter contract and its stages |
| [docs/OPERATING_RULES.md](docs/OPERATING_RULES.md) | Rules every agent follows |
| [docs/TUNING.md](docs/TUNING.md) | How role definitions are tested and changed |
| [AGENTS.md](AGENTS.md) | Instructions for agents working on this repo |

## License

MIT. See [LICENSE](LICENSE).
