# Setting up OpenShiv

OpenShiv needs macOS (the verified platform), Python 3.11+, git, and Claude Code to run the agents.
Everything else is optional and detected.

## On a new machine

```sh
git clone <bundle or remote> SHIV && cd SHIV
python3 -m shiv.setup            # idempotent; prints what it did and what it left alone
python3 -m shiv.setup --check    # report only
python3 -m shiv.monitor.server   # local monitor; open the URL it prints
```

Changing the monitor page needs Node 20.19 or later: `cd shiv/monitor/ui && npm ci && npm run build`.

What setup does:
- creates `$SHIV_HOME` (default `~/.shiv`) with a `config.json` template (no sources, no knowledge,
  default engines) and an empty `denylist.txt`;
- installs the repo's pre-commit and pre-push guard hooks;
- runs the isolation self-test;
- links Shiv's role definitions for Claude Code when `claude` is installed.

It never overwrites an existing file or hook without saying so.

Optional, by hand:
- the walls (Claude Code on macOS; `docs/ORG.md`). The installer looks for the repo at
  `~/SHIV`; for a checkout anywhere else, run it from the checkout root as
  `sudo SHIV_REPO="$PWD" scripts/install_walls.sh`, and pass the same variable to the root-owned
  copy for updates;
- the Claude desktop connector (`shiv/mcp_server.py`).

Moving the repo: `python3 -m shiv.setup export --out ../SHIV.bundle`. It checks every file
version on the branch with the guard, then writes a bundle of that branch only. Whether a given
machine may receive the code is the owner's policy decision. Runtime data, adapters and the
knowledge pack never travel with it.

## Talking to Shiv

Shiv is a Claude Code session whose working folder is this checkout. Claude Code loads the startup
brief hook, the permission rules and the sandbox from the session's working folder only. Folders
added to a session give file access; their hooks, permissions and sandbox do not load (they can
still supply skills, commands, subagents and some plugin settings, and their `CLAUDE.md` with
`CLAUDE_CODE_ADDITIONAL_DIRECTORIES_CLAUDE_MD=1`). Work in the project folders stays under Shiv's own
permissions and sandbox.

- **VS Code chat.** The Claude Code extension runs every chat in the window's first folder (checked
  in extension 2.1.341). Save a workspace file outside the repo, because it names your own paths,
  for example `~/.shiv/Shiv.code-workspace`:

  ```json
  {
    "folders": [
      { "name": "Shiv (OpenShiv)", "path": "/path/to/SHIV" },
      { "name": "my-project", "path": "/path/to/my-project" }
    ]
  }
  ```

  Open it with File → Open Workspace from File… (or `code -n ~/.shiv/Shiv.code-workspace`). Every
  Claude Code chat in that window is Shiv; the project folders are there to read and edit. Keep
  another window for plain Claude Code on the project.
- **Terminal.** `cd SHIV && claude`.
- **First start.** Claude Code asks whether to trust the folder. Once `python3 -m shiv.knowledge
  access --apply` (below) has written `.claude/settings.local.json`, the prompt lists the rules it
  pre-approves. `/status` shows which setting sources loaded.
- **Models.** No role definition sets a model: `/model` switches the session's model, and its
  subagents follow it by default. Headless engine runs use the engine's `model` in
  `$SHIV_HOME/config.json` (see "Engines and company data"); a named engine for another model is
  picked per run (`python3 -m shiv.evals trial-run --trial T --engine NAME`). Observed on 2026-12-11:
  a one-word headless call on `claude-fable-5-2` cost $1.48 in total.

## Support matrix (verified 2026-12-10)

| Platform | Isolation backend | Status |
|---|---|---|
| macOS 27 (this machine) | `sandbox-exec` | self-test passed; project adapter stages and validator trials run |
| Linux | bubblewrap (`bwrap`) | implemented; **unverified** (no Linux host run yet). Its self-test fails until host Unix sockets are blocked (seccomp), so it refuses |
| Windows | through WSL2 (Linux) | **unverified**; no native Windows backend, so native Windows refuses |

| Engine | Kind | Status on this machine |
|---|---|---|
| Claude Code (`claude -p --agent`) | agentic, tools | verified: validator trials end to end. No settings files load (managed settings only), and every command goes through `shiv/isolated.py` |
| Codex (`codex exec`) | agentic, own sandbox | runs. Here its commands need approval a headless run cannot give. It runs in its own sandbox, outside Shiv's isolation, so it gets no tool roles: reviews of evidence put in the packet, and patches for coder tasks that the runner applies (`codex-patch`; verified once live on a synthetic project) |
| command-line model (for example a local runner) | text only | verified with a stub command only; no local model installed here |

Anything not listed as verified has not been run.

Owner decisions (2026-12-10):
- Codex stays an engine for review roles only (evidence in the packet; it runs in its own sandbox,
  outside Shiv's isolation). 2026-12-11: the owner added Codex as a patch author for coder tasks. It
  still edits nothing itself; the runner checks its diff and commits it (`codex-patch`).
- On macOS, a process that leaves its process group after a command ends is not tracked (it stays
  sandboxed; replay commands cannot create processes). Documented limit.
- Linux qualification (blocking host Unix sockets) is follow-up work on a Linux host.
- VS Code's Source Control stays off in Shiv workspaces by default.

## Engines and company data

`$SHIV_HOME/config.json`:

```json
"engines": {"claude": {"kind": "claude", "data": "company", "model": "claude-opus-5-5"},
            "codex":  {"kind": "codex",  "data": "company", "tools": false},
            "fable":  {"kind": "claude", "data": "company", "model": "claude-fable-5-2"},
            "local":  {"kind": "command", "data": "company", "local": true,
                       "argv": ["<model runner>", "<model>"]}},
"roles":   {"validator": {"engine": "claude"}}
```

- An engine other than the role's own (here `fable`) runs only when picked:
  `python3 -m shiv.evals trial-run --trial T --engine fable`.
- `data: "company"` means the owner has cleared that engine to receive company knowledge and
  project packets. Any other engine is refused before anything is sent.
- A command engine marked `local` runs isolated with no network at all, so the model must run in
  that process (not behind a local service).
- `tools: false` marks an engine that cannot run commands on this machine; roles that need tools
  refuse it.
- Project code never runs in a Claude engine's own shell: its Bash tool is denied outright, and
  every command goes through the `run` tool of the local `shiv-isolated` MCP server (read-only, no
  network, only inside Shiv's review or run folders or a worktree a run created). Before any Claude
  run that uses tools, Shiv proves this on the machine with the same configuration: a direct shell
  command must not run, and a command through `run` must. The evidence is Claude's own start tool
  list and recorded tool calls plus a random file's hash returned by `run`, from a probe that must
  finish with a success result as its last event. It runs before every tool-using launch (managed
  policy can change without any file changing, so a pass is never reused; about $0.10 each); every
  result is logged to `$SHIV_HOME/engine-qualifications.jsonl`. (Verified
  2026-12-10 for the review and edit profiles; a control run with Bash allowed failed the check.) The `run` tool must
  be on the walls' MCP allowlist (`auto_tools.json`).
- The VS Code workspace shows edits live, with VS Code's git integration off (git would run
  repository-configured helpers outside the sandbox). Do not trust the workspace when asked.

## Knowledge pack (machine-local)

`"knowledge"` in `$SHIV_HOME/config.json` lists the instruction, policy, memory and project files
agents must read on this machine:

```json
{"glob": "~/path/*.md", "kind": "policy", "data": "company", "required": true, "root": "~/path/"}
```

- `python3 -m shiv.knowledge build`: indexes them, as paths and hashes only.
- `check`: shows what changed, disappeared or carries dated facts 60+ days old. The resume brief
  runs it at session start.
- `brief`: the reading list, policies first.

Access for OpenShiv sessions, all in the same machine-local config:
- `"roots"`: folders the session and its agents may read and search. They become Read allow rules,
  not working folders, so edits in them follow the write rules below.
- `"deny"`: paths that Claude's file tools and sandboxed shell commands may not read (credentials,
  transcripts, caches). The sandbox, which the apply turns on, refuses a denied path however a
  command builds it ("Operation not permitted"). Not covered: hooks, local MCP servers, and commands
  the owner lets leave the sandbox. Leaving it means a Bash call with `dangerouslyDisableSandbox`
  set, which the ask rule `Bash(dangerouslyDisableSandbox:true)` matches (Claude Code's "match by
  input parameter" rules). Checked headless in auto mode with the sandbox on: the same escape ran
  without the rule and was refused with it; an interactive session shows the ask as a prompt (not
  observed here). For such a command `scripts/read_guard.py` checks the command text only.
- `"writes"`: `"allow"` (the file tools write without asking), `"ask"` (the file tools always ask,
  in any permission mode: instructions, skills, settings, memory indexes), `"deny"` (the file tools
  never write them) and `"receipts"` (absolute or `~/` paths, matched against the absolute,
  normalized path a file tool was given; each write by Edit, Write, MultiEdit or NotebookEdit is
  logged by `scripts/write_receipt.py` in `$SHIV_HOME/writes.log`: pending
  with sha256 before, then done or failed with sha256 after, all with the tool call's id). A write
  whose pending line cannot be written is blocked. A pending line with nothing after it leaves the
  outcome unknown: refused, not finished, or finished without its line. Shell commands leave no
  receipt.

What is written without asking:
- File tools: the `"allow"` paths and, in acceptEdits mode, the session folder (`~/SHIV`), never an
  `"ask"` or `"deny"` path. Claude Code still asks for some files under `~/.claude` it treats as
  sensitive, such as Claude memory, even when an allow rule covers them.
- Sandboxed shell commands: the session folder, the per-user temp folder and `$SHIV_HOME`, except
  its control files (policy, tool lists, audit logs, the monitor token, the publish copy's identity
  and hooks) and every `"ask"` and `"deny"` path. A git command that would rewrite an ask path, such as an
  AGENTS.md in an agent worktree, has to leave the sandbox, so it asks.
- The `$SHIV_HOME` grant sits in the user settings, so it holds in every project where the sandbox
  is turned on; today that is only `~/SHIV`. With Claude Code 2.1.325 the sandbox ignored write
  grants (`allowWrite`, Edit allow rules) from the project's `settings.local.json` and took them from
  `--settings`; that is why the grant lives in the user settings.

`python3 -m shiv.knowledge access --apply ~/SHIV/.claude/settings.local.json --user
~/.claude/settings.json` writes all of it: permissions, hooks and the sandbox for sessions started
in the repo, and in the user settings only the shell's write access to `$SHIV_HOME` (with Claude
Code 2.1.325 the sandbox ignored write grants from a project's settings). With the sandbox off, as
in other projects today, those user entries do nothing. The apply replaces only entries an earlier apply added. A config that
is unreadable or has wrongly typed fields or rules, an older ledger, or sandbox settings changed by
hand stop it with nothing written.

If the apply refuses an older ledger: the ledger (`$SHIV_HOME/knowledge/applied.json`) lists the
entries each apply added, so the next apply removes only those. An unversioned ledger may claim
entries that were in a settings file before any apply, or key a file by another spelling of its
path. To recover:
1. For each settings file it names, find the file as it was before the first apply (a backup, or a
   transcript that printed it).
2. In the ledger, drop every entry that is also in that earlier copy (it was there before), and key
   each file by its real path.
3. Set `"version": 2` and apply again.
If several keys resolve to the same file, merge their entries under the real path first. Without an
earlier copy, remove from the settings file only the ledger entries you know an apply added; keep
any entry whose owner is unclear until that is settled. Then delete the ledger and apply again.

Every task packet carries the reading list, and the run records which file versions the task saw.
A missing required source stops the packet. Links are followed one level, inside a source's root.

The pack never leaves the machine, never enters the repo, and goes only to engines cleared for
company data. A new machine starts with an empty list. Something from a conversation reaches the
pack only after it is saved to a memory or instruction file.

## Connectors (machine-local)

Connector names stay on this machine: `$SHIV_HOME/connectors.txt` (server names) and
`$SHIV_HOME/mcp_tool_names.txt` (tool ids). The read list is the walls' reviewed list
(`/Library/Application Support/OpenShiv/auto_tools.json`).

- Reads: `python3 -m shiv.knowledge access --apply ~/SHIV/.claude/settings.local.json --user
  ~/.claude/settings.json` adds an allow rule for each tool on the walls' read list (OpenShiv's own
  isolated runner excluded) to the user settings, so those reads run without asking in every session,
  subagents included, unless a managed ask or deny rule covers the tool (today one Teams transcript
  tool still asks).
- Writes (intended policy): no agent makes one. Roles return proposed actions; Shiv's main session
  makes each call, and the walls' gate puts it to the owner as one prompt (any connector tool not on
  the read list). Hardware, DUT and MODS actions keep their own approval boundary.
- `python3 -m shiv.connectors probe`: one headless `claude -p --permission-mode dontAsk
  --no-session-persistence` session is asked to call each connector's health tool once (reads the
  settings already allow could also run; only the health tools are recorded). The outcome comes from
  the tool results: ok, error, unknown response, not reached or no health tool, plus authenticated
  and an account match: only for a connector whose signed-in user field is mapped in
  `$SHIV_HOME/config.json` (`"connectors": {"expected_accounts": [addresses and usernames],
  "principal_fields": {"<server>": "<dotted path>"}}`), else unknown. A mapped field that holds text
  counts when it contains exactly one address. `"health_tools": {"<server>": "<read tool>"}` probes
  another read tool (for example an identity tool where a connector has no health tool); a result
  that names the user counts as reachable.
  `$SHIV_HOME/connectors/readiness.json` keeps those fields only, no result text.
- `python3 -m shiv.connectors install-reader`: writes `~/.claude/agents/shiv-evidence-reader.md`
  (mode 600; it names this machine's connectors, as Claude Code's own session transcripts under
  `~/.claude/projects` do for any session) from `shiv/templates/evidence-reader.md`,
  with Read, Grep, Glob and the read tools of the connectors whose headless check passed. It has no
  write, shell or web tool.
- Seen once (2026-12-12): a reader spawned at the start of a headless session made no call to a
  connector it was asked to use; after the parent session loaded one of that connector's tools with
  tool search, a new reader called it. Use that as a workaround, and check that each connector the
  reader needs is available before relying on its answer.
- Agent path: spawn that reader through the Agent tool and have it call each health tool; record the
  result with `python3 -m shiv.connectors agent-check --answer FILE`, where the file gives the run's
  `checked_at`, the `checks` and a `source` ("reported by the reader", or "subagent tool results" when
  taken from the session's tool-result records). An answer older than 7 days or from the future is
  refused, a newer result for the same tool is never replaced, and a result counts only for the
  connector's current health tool; status shows it as imported.
- Command-line tools as connectors: `"clis": {"<name>": {"check": [argv of a read-only identity
  command that prints JSON], "principal_field": "email", "allow": [Bash rules for read subcommands],
  "ask": [Bash rules for write subcommands], "hosts": [network hosts], "unsandboxed": [patterns]}}`.
  The probe runs each check directly. `--user` adds the allow and ask rules to the user settings, the
  hosts to `sandbox.network.allowedDomains`, and the patterns to `sandbox.excludedCommands`. Use them
  for the reviewed read commands of a CLI that cannot run in the sandbox. Seen on one Mac (2026-12-12):
  a Go CLI failed TLS verification in the sandbox, and a Python CLI failed while loading its
  certificate bundle, a `.pem` file the deny list hides. Their read commands then ran outside the
  sandbox, still under their permission rules. In the same check, the Python CLI's read written as a
  compound command (`<cli> ... > /dev/null && echo ...`) failed while the plain command worked, so
  write these reads as plain commands. Write allow rules with the subcommand before any `*`; ask rules may put `*` on
  both sides and win over allow rules. Their agent-path check runs the check command from an OpenShiv
  session's shell (`"source": "session tool results"`).
- `python3 -m shiv.connectors status`, and the Control view of the monitor (owner sign-in), show per
  connector: reads, other tools (ask), headless check and its age, account (verified, mismatch,
  unknown), agent path and "ready for agents" (both checks ok within 7 days, no account mismatch).
  Requested services with no connector show "not configured". "Ready for agents" is routing guidance:
  Shiv sends evidence questions only to those connectors and regenerates the reader when status marks
  it stale (older than 7 days, or its connectors or read tools changed); nothing enforces it at run time.
  The account column is "verified" only for a mapped principal field that matches.

