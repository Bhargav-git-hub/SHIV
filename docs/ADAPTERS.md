# Project adapters (contract v1)

A project plugs into OpenShiv through one file, `shiv-adapter.json`, kept in that project's own
workspace. The framework reads it through a path given at run time and never copies it, or
anything it points to, into this repo. Nothing in the contract assumes one operating system, agent
runtime or model: machine-specific values (interpreter paths, folders) live in the adapter, and
isolation comes from a backend that fails closed where none is available.

The adapter says where the code is, what agents may change, how to test it offline, and which
stages lead from saved inputs to a live run. Everything outward stays with the owner: pushes, merge
requests, messages and live runs.

## The file

```json
{
  "schema": "shiv-adapter/v1",
  "name": "example-parser",
  "repo": "~/work/example",
  "base": "feature/parser",
  "worktree_root": "~/work/example-worktrees",
  "records": "~/work/notes/example-shiv",
  "instructions": ["CONTRIBUTING.md", "lib/parser/AGENTS.md"],
  "write_scope": ["lib/parser"],
  "protected": ["lib/core", ".ci.yml"],
  "pythons": ["/usr/bin/python3", "/opt/python3.12/bin/python3.12"],
  "suites": [{"cwd": "lib/parser", "discover": "tests", "package": "parser"},
             {"cwd": "lib/core", "discover": "tests"}],
  "checks": [["python3", "scripts/validate.py"]],
  "stages": [
    {"name": "offline", "kind": "offline"},
    {"name": "replay", "kind": "replay", "cwd": "lib/parser", "env": {"PYTHONPATH": "src"},
     "inputs": ["lib/parser/tests/fixtures/*/"], "expect": ["record.json"],
     "command": ["{python}", "-m", "parser.replay", "{input}", "--out", "{out}"]},
    {"name": "bench", "kind": "live", "runbook": "~/work/notes/BENCH_RUNBOOK.md"}
  ]
}
```

| Field | Meaning | Checked when the run is created |
|---|---|---|
| `repo` | the project's git checkout; Shiv makes its own worktrees from it | is a git repo |
| `base` | ref that task branches start from | resolved once to a commit SHA, stored on the run |
| `worktree_root` | where Shiv's worktrees go | real path outside `repo` and this framework repo |
| `records` | the run workspace for task files, reviews and receipts; the runner writes reports there only under `records/runs/<run>/` (extracted trees, frozen inputs and the replay cache are runtime data under `$SHIV_HOME`) | real path outside this framework repo |
| `instructions` | repo files every task packet must read | exist at the base SHA; listed in the packet footer |
| `write_scope` | paths agents may change | relative, no `..`; matched by path component, so `lib/parser` does not cover `lib/parser2` |
| `protected` | paths no task may change, even inside `write_scope` | as `write_scope` |
| `pythons` | absolute interpreter paths; every suite must pass on each | exist; real paths and versions recorded; two entries resolving to one interpreter are refused |
| `suites` | stdlib `unittest` discovery (as the project's CI runs it): working folder, test folder, and optionally the `package` under test, which must not be importable from the bare interpreter (so the tests import the candidate's copy) | folders exist at the base SHA |
| `checks` | extra offline commands from the repo root; `python3` means the first of `pythons` | argv lists |
| `stages` | ordered path from saved inputs to a live run (below) | unique names; the first is `offline`; only known placeholders |

Paths may start with `~`. Unknown fields at any level are refused, so a typo cannot silently drop a
rule. Placeholders: `{python}`, `{input}`, `{out}`, also inside an argument (`--out={out}`). Working
and test folders may be `.` (the repo root). Stage names use letters, digits, `.`, `_` and `-`. A
replay stage may list `expect`: output files that must exist, be non-empty and not be links. Replay
`inputs` are globs; one ending in `/` matches folders only.

## Stages: from saved inputs to a live run

| Kind | What Shiv does | Gate for integration |
|---|---|---|
| `offline` | every suite on every interpreter, then each check, in a worktree at the candidate SHA | `offline` must pass |
| `replay` | freezes one input manifest (below), runs `command` on it at the base SHA and at the candidate SHA, and compares | `replay` must pass, or every changed input must carry a recorded acceptance |
| `live` | writes a draft into `records/runs/<run>/live/` naming the candidate SHA, the offline and replay evidence, and the owner's runbook; never runs anything | none; the owner approves and runs each live action, and the managed walls ask on hardware commands |

**Replay inputs.** Relative globs are read from the base SHA; absolute globs are read in place. The
runner copies the matches once into a runner-owned, read-only folder and records each input's id
(its path) and content digest. Base and candidate run on that same copy, so a fixture change in the
candidate cannot look like a code change. No match, or a missing input, is an error. A failed run
(exit code, timeout) is reported separately from an output difference. The result per input is a
manifest of output files and their digests; for changed JSON files the runner lists the changed
top-level keys. Inputs the candidate adds are replayed and reported, but not compared. Base results
are cached by base SHA, adapter digest, interpreter and input manifest, and only when every base
replay succeeded. Inputs the candidate adds are run at the candidate only: reported, and an
execution failure there fails the gate.

**After a live run.** Its output folder is prepared as a replay input (the project's runbook says
how, including sanitising before anything becomes a fixture). A bug found on hardware then becomes
an offline regression test, so the fix is an ordinary offline task. A new bench or chip becomes a
live target only after the project documents its bench mapping, capture and stop criteria, and
expected output files.

## How the runner enforces it

- `run-new --adapter FILE` validates the file, stores its path, sha256, base SHA and interpreter
  versions on the run. Every later runner command refuses if the file has changed.
- The CEO task's scope must sit inside `write_scope` and outside `protected`. Child scopes already
  sit inside their parent's.
- `stage --run R --task T --name N --commit C` runs one stage for task T. Its gate evidence holds the base SHA, the
  candidate SHA, the adapter digest, the interpreter versions and, for replay, the input manifest
  digest. Only the run's base and its recorded candidates can be staged.
- `stage ... --input FOLDER` replays one owner-chosen folder, taken literally (no glob), (for example a prepared bench capture)
  instead of the stage's inputs. Its gate is `adapter:<stage>:capture`, reported but never a
  substitute for the stage's own gate.
- `replay-accept --run R --stage S --candidate C --inputs ID... --reason TEXT` records that the
  listed output changes are intended. It must list exactly the changed inputs, and it is bound to
  that gate's evidence.
- `integrate` re-checks the adapter digest and requires the `offline` and `replay` gates for the
  same candidate SHA. It refuses a candidate whose diff from the base touches a `protected` path
  or anything outside `write_scope` (renames count on both sides), or adds a symlink or submodule.
- The commit's files are written straight from git objects into a runner folder: nothing is
  checked out, so no hook, filter or attribute runs. A commit with a symlink or submodule, or with
  two names that differ only in case or Unicode spelling, is refused. The tree is hashed after extraction and re-hashed before every step.
- Isolation: every project command runs in the platform's isolation backend. On macOS that is
  `sandbox-exec`: no network, no IOKit, no device access beyond null, zero, random, urandom, the
  process's own descriptors (`/dev/fd`) and `/dev/dtracehelper`, no service lookups beyond the two
  Python needs, and writes only to a throwaway home (plus the replay output
  folder). The source tree is not writable. Where no backend exists, the runner refuses. A timeout
  or a process left alive counts as a failure.
- Every mutating runner command refuses after the adapter file's bytes change; the run keeps its
  pinned base SHA even if the base branch moves or is deleted. Options cannot be abbreviated.
- Project suites run as the project's CI runs them (working folder importable, environment and user
  site ignored), after the standard library's `unittest` is imported, so a project module of that
  name cannot replace the runner.
- Owner decisions raise a prompt: the managed shell gate asks before `run-new --adapter`,
  `replay-accept`, `advance --stage integrate`, and any command naming the run database.

## Limits

- Tests run with the standard library `unittest`. A project that needs installed packages needs a
  later contract version.
- The sandbox confines writes and network. It does not hide files the user can read.
- The runner checks what reaches integration. An agent's own file tools during a task are limited
  by the session's permission rules and walls, not by the adapter; enforcing scope there waits on
  the restricted-user decision.
- `replay-accept` and the agreement file are recorded, not authenticated: on one user account the
  runner cannot tell the owner from an agent. The shell-gate prompts make an agent's attempt
  visible; the restricted-user decision would close it.
- Any commit that descends from the base can be staged. This cannot mislead integration, which
  needs every gate, including the runner-written `test` gate, on one candidate.
- Replay commands may not create processes, so nothing can still be writing their output when it
  is hashed. Suites and checks may; a process that leaves its process group (for example with
  `setsid`) is not tracked after they exit, but it stays inside the sandbox and cannot change a
  verdict already read from their output.
- The frozen acceptance suite (the `test` gate) still reports from inside the candidate's
  interpreter. Integration also needs the project's own suites, the replay gate, validation and
  agreement, and the owner's push.
