# OpenShiv

A reusable multi-agent setup on Claude Code. Builders are separate from checkers: Codex writes the
acceptance tests and a fresh Claude agent validates. Every agent is observable, and agent definitions
change only through measured evaluation. Design: [docs/DESIGN.md](docs/DESIGN.md); org and gates:
[docs/ORG.md](docs/ORG.md); rules for every agent: [docs/OPERATING_RULES.md](docs/OPERATING_RULES.md).

## What runs today

| Command | What it does |
|---|---|
| `python3 -m shiv.telemetry.collect` | Reads Claude Code transcripts (`~/.claude/projects`) into `$SHIV_HOME/shiv.db` (default `~/.shiv`). Metadata only, no message text. |
| `python3 -m shiv.verify [--live]` | End-to-end check of every phase on a synthetic project in a throwaway runtime; `--live` adds this machine's walls, knowledge, engine containment and one validator trial (about $0.40). |
| `python3 -m shiv.setup [--check \| export --out FILE]` | Set up this machine (idempotent), report, or export a checked bundle of the repo. Guide and support matrix: `docs/SETUP.md`. |
| `python3 -m shiv.publish sync \| status` | Mirror this repo's current commit into the publish copy (`$SHIV_HOME/publish/SHIV.git`, a bare clone of the owner's personal GitHub repo) after the repo guard has checked every file, the message and the identity; the post-commit hook runs it after every commit. Never pushes. |
| `python3 -m shiv.monitor.server [--port 8765] [--read-only]` | Local monitor. Open the URL it prints (it carries an access token). Tabs: Org (live org chart of Shiv's org: each agent's status, live work and sign-offs), Agents, Runs (org tree, gates, budgets, events), Evals, Control (sign in with the code printed once at start: pause, resume, cancel, close, stop runner processes, accept replay changes, integrate, open in VS Code). |
| `python3 -m shiv.runner ...` | The run record: tasks, gates, budgets, Codex runs, sandboxed tests, mutation scoring. |
| `python3 -m shiv.adapter check FILE` | Validate a project's `shiv-adapter.json` (contract: `docs/ADAPTERS.md`). Runs use it with `shiv.runner run-new --adapter FILE` and `shiv.runner stage`. |
| `python3 -m shiv.evals roles \| report` | Role scores per run and validator trial results. |
| `python3 -m shiv.tools [--function F \| --matrix]` | Tools each org function may use; `--matrix`: tools by host and gate, and what each engine may use. |
| `python3 -m shiv.knowledge build\|check\|brief` | Machine-local knowledge pack: index, changes, reading list. |
| `python3 -m shiv.vscode open --run R` | Open a run's task worktrees and records in VS Code. |
| `python3 -m shiv.evals trial-run --trial T [--engine E]` | Run a validator trial through an engine (Claude Code, Codex or a command-line model). |
| `python3 -m shiv.brief task\|resume` | Packet footer for a subagent; resume brief after compaction. |
| `shiv.mcp_server` | The same data in the Claude desktop app (read-only MCP over stdio). |

Python 3.11+, standard library only. The gates run on the system `/usr/bin/python3` (3.9).

## Where things live

- This repo: framework code and generic docs only.
- `$SHIV_HOME` (`~/.shiv`): telemetry DB, run records, eval cases, logs, local config, commit denylist.
- Project material (adapters, task files, reviews) stays in each project's own workspace.
- The commit guard `scripts/check_clean.py` blocks runtime data and denylisted terms.
- The gates are installed root-owned; see "Walls" in [docs/ORG.md](docs/ORG.md).
