# Agent instructions: OpenShiv

- Scope: framework code and generic docs only. Never add project material (adapters, eval cases,
  fixtures, task logs, reviews, names of projects, chips, people or hosts); it belongs in that
  project's workspace. Runtime data goes to `$SHIV_HOME` (default `~/.shiv`), never the repo.
- Guard: `.git/hooks/pre-commit` -> `scripts/check_clean.py` (install:
  `ln -sf ../../scripts/check_clean.py .git/hooks/pre-commit`). Check all tracked files:
  `python3 scripts/check_clean.py --all`. The denylist is local (`$SHIV_HOME/denylist.txt`).
- Standard library only at run time, Python 3.11+. Monitor binds 127.0.0.1 only. Its page is React
  (`shiv/monitor/ui`), built with Node into `shiv/monitor/static`, which is committed.
- Entry points: `python3 -m shiv.telemetry.collect`, `python3 -m shiv.monitor.server`,
  `python3 -m shiv.mcp_server` (stdio MCP for the Claude desktop app).
- Stored telemetry is an allowlist (ids, links, role, description, model, times, token totals,
  tool counts, file paths). Do not add prompts, tool outputs or message text. Render as text only.
- Tests: synthetic transcripts only (no real transcripts or paths in fixtures).
- Push only with the owner's yes; no remote is configured by default.
- Operating rules for every agent (where files go, file handling, keeping records current, context
  and compaction): `docs/OPERATING_RULES.md`. Run Shiv sessions from this main checkout so the SessionStart
  hook in the untracked `.claude/settings.local.json` (fixed path to this checkout) prints
  `python3 -m shiv.brief resume` after startup, resume and compaction. Every subagent packet ends with `python3 -m shiv.brief task --run R --task T`.
- Unit tests: `python3 -m unittest discover -s tests -t . -v` (and `-s tests` without `-t`; both
  must pass). Every test module starts with the runtime header, which points `SHIV_HOME` at a fresh
  throwaway folder kept in interpreter state, so no test can touch the real `~/.shiv`. Keep it on
  new test modules. Inside a sandbox (an engine's `run` tool, Claude Code's sandboxed shell) the
  tests marked `@outside_sandbox` skip, with the reason in the output, so a pass there does not cover
  them. Before committing any change, also run the suite on macOS outside a sandbox, where nothing
  skips.
- Setup, export and the support matrix: `docs/SETUP.md` (`shiv/setup.py`). Engines (`shiv/engines.py`)
  run roles on Claude Code, Codex or a command-line model; project code runs only through
  `procs.isolate` or `shiv/isolated.py`, after the backend's self-test. Knowledge pack:
  `shiv/knowledge.py` (machine-local, pointers only). Monitor control: `shiv/monitor/control.py`.
- Project adapters: contract in `docs/ADAPTERS.md`, loader `shiv/adapter.py`, stages in
  `shiv/runner/stages.py`. Adapter files and everything they name stay in the project's workspace.
  Project code runs only through `procs.isolate` (fails closed where no backend exists); tests for
  it use a synthetic git repo in a temp folder (`tests/test_adapter.py`).
- Writing: run the `unslop` skill over every human-readable text before it is final (docs, comments,
  commit messages, reports); facts, numbers, flags and paths stay unchanged.

## Gotchas (learned 2026-12-10)

- Headless `claude -p`: `--allowedTools` and `--disallowedTools` take several values, so pass the
  prompt on stdin. An allow rule only pre-approves; read-only shell commands are auto-allowed
  anyway, so only a deny rule blocks. Engines deny Bash and run commands through the
  `shiv-isolated` run tool; `engines.qualify_claude` proves that before every tool-using launch.
- An agent definition linked into `~/.claude/agents` mid-session appears in that session only after
  a delay. Trials run in fresh headless sessions, which load it at once.
- In the macOS sandbox, git needs to stat every parent folder of a path under the home folder.
  `procs._sbpl` allows that metadata, never a listing of home.
- The commit guard checks the staged blobs: after removing a denylisted term, `git add` again.
- Codex under `codex exec` cannot run commands on this machine (the approval request fails). Put
  the evidence in its prompt; its spec tests run here unmodified.
- Codex writes code only as a patch: `python3 -m shiv.runner codex-patch` takes the one ```diff
  block of its answer and commits it in the coder task's worktree (stages.apply_patch docstring).
  Refused by the checks (event codex_patch_refused, no objects left): out of scope or protected
  (letter case ignored), instruction files (AGENTS.md, AGENTS.override.md, CLAUDE.md), `.claude/`,
  `.codex/`, `.mcp.json`, git attributes, submodules or hook folders, links, files in the way,
  tracked files changed on disk, or a branch that moved while Codex worked. After that the objects
  are in the repository; a failure to land is codex_patch_failed and is undone (a failed undo is
  reported, with journal.json in the call's folder). The lock fences runner steps only, not agents
  writing the worktree. Integration still needs test and validate gates from tasks outside the
  build side and an evaluate gate, all on that commit.
- Changes to `scripts/bash_gate.py`, `scripts/mcp_gate.py`, `$SHIV_HOME/auto_tools.json` or the ask
  rules take effect only after the owner runs the installer. The run tool
  (`mcp__shiv-isolated__run`) must stay on the MCP allowlist.
- The monitor and the desktop connector show Shiv's own agents only. A Claude subagent counts as
  Shiv's only through its launch record: `task-state --state launched --agent-id A` stores the
  launching session (`--session`, default `CLAUDE_CODE_SESSION_ID`; refused without both), and
  `Store.agent_links()` matches `<session>/<agent id>` exactly. A launch recorded without its session
  stays unlinked until the owner records the session in the monitor's Control tab
  (`attach_session`; only `launch_session` events by "owner (monitor)" count). Never recover it by
  parsing shell commands in transcripts (quoting, newlines and variable changes make that unsafe).
  The `shiv:<task>` tag in a description is a label, never a link.
- The monitor's cost total adds the `cost_usd` recorded for validator engine trials. The monitor
  sets `cost_usd` to `None` on Claude subagent and Codex rows, so linking more of those rows leaves
  the total unchanged.
- Change the monitor page in `shiv/monitor/ui/src`, run `npm ci && npm run build` there, and commit
  `shiv/monitor/static` with the change. Never edit `static/` by hand. Check the page in a browser,
  not only with the type check: headless Chrome caught focus lost after React Flow re-rendered and a
  theme button that skipped a step.
- Org view statuses come from `shiv/monitor/org.py` (rules in its docstring). A task's final state
  always wins, and a status without a live signal says so ("running" is unconfirmed). Live work
  returns tool names, times and counts only, never tool inputs: a linked transcript can still hold
  text copied from elsewhere.
- Access for OpenShiv sessions is machine-local: `"roots"`, `"deny"` and `"writes"` in
  `$SHIV_HOME/config.json`, applied with `python3 -m shiv.knowledge access --apply
  ~/SHIV/.claude/settings.local.json --user ~/.claude/settings.json`. It adds the read guard and
  write receipts (hooks) and turns on Claude Code's shell sandbox, which enforces the read denials
  and write limits for sandboxed commands (not for hooks, MCP servers or commands the owner lets
  leave the sandbox). With Claude Code 2.1.325 the sandbox ignored write grants in project settings,
  so `$SHIV_HOME` is opened in the user settings. Never put a company path or name in the repo.
- Connectors: `shiv/connectors.py` (inventory, probe, readiness, generated evidence reader;
  template in `shiv/templates/`). On this Mac connector names are in `$SHIV_HOME`, the read allow
  rules in `~/.claude/settings.json`, the generated `~/.claude/agents/shiv-evidence-reader.md` and
  Claude Code's session transcripts; never commit any of them. Reviewed reads are pre-approved
  (managed ask and deny rules still apply); writes are meant to come only from Shiv's main session,
  one owner prompt each. Command-line tools (for example a platform CLI) join through
  `"connectors": {"clis": ...}`: read subcommands allowed, write subcommands ask. Details:
  docs/SETUP.md "Connectors".
- Two copies: this repo (this Mac, work history) and the publish copy (`$SHIV_HOME/publish/SHIV.git`,
  a bare clone of the owner's personal GitHub repo, personal identity, on top of his LICENSE commit;
  approved target and identity in `$SHIV_HOME/publish/config.json`). The post-commit hook runs
  `python3 -m shiv.publish sync`, which checks every file, the message and the identity with the
  repo guard before writing anything there; a denylisted file stops it and leaves the copy unchanged.
  Fix the cause here; never edit the publish copy by hand, and never push it without the owner's yes
  (he pushes every other week).
- Sign-offs are attributed only through stored links: the run's build gate names the coder task,
  and later gates on the same candidate sign off that task's work. Anything else is listed as not
  linked to an assignment.
