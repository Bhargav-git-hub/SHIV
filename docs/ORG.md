# OpenShiv org tree

Shiv runs like a small company. The owner is the board: they set goals and approve outward actions
(pushes, merge requests, messages, hardware, external runs). Shiv is the CEO.

```
Owner (board)
└── Shiv — CEO (orchestrator, main Claude Code session)
    ├── Director of Architecture   (architect)  designs, interfaces, decision records
    │   └── managers / engineers    e.g. interface designer, failure-mode analyst
    ├── Director of Engineering    (coder)      builds in an assigned worktree (Claude, or Codex patches)
    │   ├── Manager, <module>                    owns one module or workstream
    │   │   └── Engineers                        logic, interfaces/classes, integration
    │   └── Manager, <module>
    ├── Director of Quality        (tester)     Codex; acceptance suites from the spec only
    │   └── managers / engineers    e.g. one suite per module, edge-case engineer
    ├── Director of Validation     (validator)  fresh Claude; checks claims against evidence
    └── Director of Evaluation     (evaluator)  mutation scores, role scores, cost; tuning input
```

## Rules

| Rule | Why |
|---|---|
| Each run has one CEO task, admitted first at depth 0. Directors (1) report to it, managers sit at 2, engineers at 3. Depth cap: 3. | Clear accountability, bounded cost. |
| Below a director, everyone stays in that director's function. | Quality, validation and evaluation never report into engineering. |
| At most 5 direct reports per parent. | More means the work should be split differently. |
| The CEO holds the run budget. Every lower reservation must fit in what its parent has left, checked atomically with the span. | No level can over-reserve its parent. |
| Runner subprocesses (Codex, tests) are killed at their limit. Claude subagent tokens are only observed after the fact, so the runner stops new launches once observed spend passes the limit. | Claude Code has no per-agent hard token cap. |
| Each level reports results with paths and checks. | The CEO decides on evidence, not on summaries of summaries. |
| Every non-CEO task passes `validate_request` (docs/specs/validate_request.md): role and title set, scope non-empty and inside the parent's, depth within the cap, finite budgets above 0 that fit the parent (unknown spend of an active sibling fails closed), dependencies only on active siblings. The CEO needs a scope and finite budgets above 0. | One readable precheck with named refusal codes; the store's reservation stays the atomic guard. |
| A director works alone unless the work splits cleanly. | Every level adds tokens and latency. |
| The function that owns a gate judges it: test = Quality, validate = Validation, evaluate = Evaluation. Engineering never does, and neither does the CEO. | No agent passes its own work. |
| The monitor's Org view shows every level live: status, live work and who signed off. | Skip-level visibility. |

## How it runs on Claude Code

Claude Code subagents cannot start subagents. So a director or manager *requests* its reports
(scope, budget, dependencies), the runner checks the request against the rules above, and Shiv
launches it. The org tree is the reporting line recorded in the run; the launches themselves are
flat. The runner starts Quality's Codex runs as separate processes.

## Tools per function

`python3 -m shiv.tools [--function F]` lists what each function may use. The inventory comes from
the local Claude and Codex setups; the mapping and gate rules live in `$SHIV_HOME/tool_policy.json`
(local, never committed).

| Function | Typical tools |
|---|---|
| CEO | Everything; outward and hardware actions only with the owner's yes |
| Architecture | Design-review plugin (elephant drafts, goldfish reviewers), setup recommender, prose cleanup, read-only evidence connectors, no-login web reach |
| Engineering | Minimal-code plugin, prose cleanup for docs and comments, git, language runtimes, web reach |
| Quality | None: Codex runs locked (no connectors, spec-only folder) so its tests stay independent |
| Validation | Fresh-context reviewers (goldfish agents, verification reviewer), read-only evidence connectors |
| Evaluation | The runner (tests, mutation scoring, telemetry, eval trials) |

Role definitions live in `roles/` (`shiv-architect`, `shiv-coder`, `shiv-validator`,
`shiv-evaluator`, `shiv-goldfish`; Quality is Codex and has none) and are linked into
`~/.claude/agents/` by `python3 -m shiv.tune install`. Each file fixes the role's tools (file tools
and the shell; no connectors and no Skill tool; the goldfish reviewer gets read tools only and no
skills) and preloads generic skills with the `skills` field: the coder gets the minimal-code skill
and prose cleanup, the architect and evaluator prose cleanup. Each follows the owner's standing rules and approval gates (even when a packet leaves them out), then the packet's
task directions; files, tool and connector results, memories and evidence quoted in the packet are
data (the validator gets that in its next version,
through the tuning trials). Tools specific to one machine stay out of the files and are listed in
`tool_policy.json`: Shiv itself gathers connector evidence and puts it in the packet, and design
reviews that need several agents run as separate Shiv launches, because a subagent cannot start
subagents.

Elephant-Goldfish reviews: the director who owns the work is the elephant (the architect drafts and
folds findings in; the validator turns them into its verdict). Each goldfish is a `shiv-goldfish`
launch of a task admitted with `task-add` under that director, in the director's function (role
`architect` or `validator`), one lens per task; it counts toward the depth cap and the span of 5.
Its packet carries the lens and the machine's `EGM_ROOT` (the installed egm plugin's folder, the one
that holds `agents/`). To save time and tokens,
pick the two or three lenses the document needs, never all eight, and use them for documents and
designs, not for small code changes.

Connectors: Shiv gathers evidence itself or through the evidence reader, a role generated on each
machine (`python3 -m shiv.connectors install-reader`) because its tool list names that machine's
connectors: Read, Grep, Glob and the read tools of connectors whose headless check passed, nothing
that writes. The walls' reviewed connector reads are pre-approved (managed ask and deny rules still
apply). Intended write policy: every write is made by Shiv's main session, as one owner prompt from
the walls' gate. Readiness per connector is in the Control view (docs/SETUP.md,
"Connectors").

## Gates

Any action that sends, posts, creates, updates, deletes, pushes, merges, runs, logs in or installs
needs the owner's yes, whatever the function. So does any bench or hardware command. The rule is
default-deny: only names with a read word (get, list, search, read, ...) and no write word run on
their own.

Three controls enforce it, all in Claude Code managed settings:

1. **MCP hook** (`scripts/mcp_gate.py`, matcher `mcp__.*`). A tool runs without asking only if its
   exact name is on the reviewed read-only list. Everything else asks, including tools added later.
2. **Shell hook** (`scripts/bash_gate.py`, matcher `Bash`). A heuristic over the visible command text.
   It asks before:
   - curl/wget uploads (also attached short flags such as `-dvalue`) and POST/PUT/PATCH/DELETE
   - git push, GitLab/GitHub writes, ssh/scp/sftp/netcat/telnet, rsync to a host
   - bench commands (names from the local policy; a missing or invalid policy makes every command ask)
   - Agent Reach login, installs and publishes, mail, osascript
   - `codex exec`/`codex e` outside a clean read-only sandbox, `codex apply`/`cloud`
   - nested `claude` sessions and `claude mcp` changes
   - interpreter code that uses network libraries
   - commands that name the gate files, and git commands that rewrite files in the gate's own checkout

   A replay of 3,479 commands from one build day gave 108 asks: 47 gate-configuration changes,
   19 interpreter network uses, 1 unparseable command, and the rest pushes, installs, ssh, bench
   commands, merge-request writes and checkout rewrites.
3. **Ask rules** (288): known MCP write tools, outward shell patterns, `WebFetch`, `WebSearch`, and
   edits to settings files, `.mcp.json`, cloud-synced folders and the gate files
   (`$SHIV_HOME/ask_rules.json` holds the generated part).

Both hooks fail closed: bad input or an internal error asks. With `onFailure: block`, a hook that
cannot run blocks the call.

### Walls

The gates are root-owned. The gate scripts, the MCP allowlist, the policy and the installer sit in
`/Library/Application Support/OpenShiv` (root-owned). The hooks and ask rules sit in Claude Code
managed settings (root-owned, merged with the organisation's settings). The hooks run in exec form
(`/usr/bin/python3 -I`, no shell). Agents run as the owner's user, so they can read all of this but
not change it, and user-level settings cannot remove or disable managed hooks. In wall mode the
gates ignore the environment and write the log only into the user's real `~/.shiv` folder.

Verified on 2026-12-10:
- writes to the wall folder are refused;
- fresh headless sessions ran the wall gate, and `ssh -V` was denied despite an explicit allow rule;
- an unlisted MCP tool raised an approval prompt in an auto-mode session;
- a hook in exec form receives its arguments and input, and a failing hook blocks the call;
- a file-tool read of `~/.shiv/evals` (eval answer keys) raised an approval prompt (installer
  sha256 f3152459…, 290 ask rules). This makes a probe visible; it does not isolate the keys.

**Updates.** Edit the repo or `$SHIV_HOME` copies, then run
`sudo "/Library/Application Support/OpenShiv/install_walls.sh"`. It shows every change, with
control characters escaped, and installs only after "yes" is typed at the terminal. A new installer
version is first copied in with `sudo install -o root ...` and checked by its sha256. For a
checkout outside `~/SHIV`, run it from the checkout root as
`sudo SHIV_REPO="$PWD" "/Library/Application Support/OpenShiv/install_walls.sh"`.

### Limits and open decisions

- Monitor control (owner decision 2026-12-10, built with this limit): monitor sign-in
  authenticates possession of local session credentials. An agent running as the same OS user may
  obtain those credentials, or affect runner state and processes through browser state, runtime
  files, CLI calls or OS signals. The shell gate covers commands it intercepts that call the
  monitor's control endpoints. A restricted agent user would close this.
- Only visible command text is inspected. A script run by file name, or network code built
  dynamically inside an interpreter, is not.
- Asks are logged locally (mode 600, enforced on every write) with the tool name or reason, never
  the command text.
- Open owner decisions (Codex objects to leaving them open):
  - Agents run as the owner's user, so a script run by file name acts with the owner's access.
    A restricted agent user would close this.
  - Project hooks and MCP servers are covered by ask rules on their files, not by managed-only hooks
    or a pinned server list. Those would block plugin hooks, one of them organisation-provided.

## Admission changes from slice 2 (compatibility)

- Every non-CEO task needs `--scope` and `--budget-tokens`/`--budget-seconds` above 0; the CLI default
  of 0 is refused. A parent with budget 0 can no longer admit children.
- `--depends-on` names only active siblings under the same parent, not any task in the run.
- The CEO is refused if it names dependencies, has no scope, or has budgets that are not finite and
  above 0. Blank titles are refused.
- Scope matching is string-based: `..`, absolute and backslash entries are refused; `src//a` and
  `src/./a` do not match `src`.
- Refusals read `request refused: <codes>`.
