# OpenShiv operating rules (every agent)

The CEO session follows all of this. Subagents get the packet footer at the end of this file in
every packet (`python3 -m shiv.brief task --run R --task T` prints it with their own paths).

## 1. Where files go

| What | Where |
|---|---|
| Framework code, generic docs, tests with synthetic data | this repo (the commit guard blocks runtime data and denylisted terms) |
| Run records, ids, specs, frozen suites, subagent returns, Codex outputs | `$SHIV_HOME/runs/<run>/` |
| Task records: checkpoint, review positions, agreement notes | `$SHIV_HOME/records/<date>-<slug>/` |
| Coder worktrees | `$SHIV_HOME/worktrees/<slice>/`, one per coder task, on its own branch |
| Per-task scratch | `$SHIV_HOME/runs/<run>/scratch/<task>/`; nothing you need later |
| Backups of any settings or app config before an edit | `$SHIV_HOME/` |
| Project material (adapters, cases, evidence) | that project's workspace, never copied into the repo |

## 2. Handling files
- Read a file before you edit it. Look at a target before you overwrite it. Do not delete outside
  scratch without the owner's yes.
- Write only the paths your packet allows; one writer per path. Never touch another branch.
- Use absolute, quoted paths.
- Frozen files (a spec a gate cites, an acceptance suite) are never edited; a change is a new file
  with a new hash.
- Third-party downloads: put each in its own empty folder, read them as text first, run nothing
  from that folder, verify checksums of binaries, read hooks and scripts before enabling them, and
  run Python over them with `-I`.
- Never print, store or commit secrets. Runtime files that hold usage or tokens are mode 600.
- Named sources (Codex files, Claude files, the shared workspace) are read-only, except where their
  owner allows a write (receipts).
- Timestamps come from `date` in the same command, never from estimation.

## 3. Writing

- Before any human-readable text is final, run the `unslop` skill over it: docs, READMEs, code
  comments and docstrings, commit messages, reports, review positions, merge-request text, drafts.
  Never over code logic or machine formats (JSON, schemas, payloads).
- Unslop removes filler and AI tells; it never changes a fact, number, flag, path or constraint.
  Check that after the rewrite.

## 4. Keeping records current
- Every step goes through the runner: `task-add`, `task-state` (with the runtime agent id at
  launch), gates, `advance`. The run record is the source of truth.
- Ids live in `$SHIV_HOME/runs/<run>/ids.env`. Source that file; never retype ids from memory.
- The CEO updates the task's `CHECKPOINT.md` (goal and the owner's exact words, done, next, paths,
  open questions) at each milestone and before every long operation (a subagent launch, a Codex run,
  a test or mutation run).
- Subagents write their result to the return path in their packet, then end with the same JSON.
- A lesson the next agent needs goes into `AGENTS.md` in the same commit as the change. Owner
  preferences go into the CEO's own memory, not the repo.

## 5. Context and compaction
- After a compaction or resume, the CEO runs `python3 -m shiv.brief resume` (a SessionStart hook
  in the main checkout's untracked `.claude/settings.local.json` prints it automatically, from a
  fixed path, so a candidate worktree never runs it), re-reads the checkpoint and the run record, and
  sources `ids.env` before acting.
- Keep context lean: use grep or head on large files, never read a subagent's transcript, and
  delegate wide reading to a subagent that returns a summary.
- A subagent near its context limit writes `{"status": "partial", "remaining": [...]}` to its
  return file and stops. The CEO continues it with SendMessage, or starts a fresh agent of the same
  role with that file.
- Codex prompts stay under about 60 KB; split larger ones.
- Validators always start with a fresh context.

## 6. Time, then tokens
- Save the owner's time first, then tokens. Take the shortest path to a complete, checked result.
- The CEO does small work itself. It launches a subagent only for a required gate (docs/ORG.md) or
  when parallel work clearly saves wall-clock time; one agent per role per change unless the work
  splits cleanly.
- Every subagent is a shiv-* role, admitted with `task-add` under the director of its function and
  linked with `task-state --state launched --agent-id`. No other agent types do Shiv work.
- Reviews: one round that lists every finding, fixed in one pass. A second round only for a real
  must-fix; Codex agreement stays within two rounds. Large work (MR reviews, code or architecture
  design) may take a fuller review.

## Packet footer

<!-- packet-footer:start -->
Operating rules (OpenShiv run $run, task $task):
- Allowed writes: $scope, plus your return file and scratch folder below. Read before you edit; never delete; touch no other path or branch.
- Return file: $ret. Scratch: $scratch (nothing you need later).
- Never print or store secrets. Third-party downloads go in their own folder, are read as text first, and nothing runs from there.
- Never write project material (project, chip, person or host names, evidence, adapters) into the framework repo; it belongs in the project workspace.
- Outward or hardware actions (messages, posts, pushes, merge requests, bench runs, logins, installs) need the owner's explicit yes: stop and report the request instead of acting.
- Timestamps from `date`. The spec and acceptance suite are frozen: read-only.
- Before finishing, run the unslop skill over every human-readable text you wrote (docs, comments, commit messages, reports); keep every fact unchanged.
- Save time first, then tokens: shortest path to a complete, checked result; list every finding in one pass. Budget: $budget_tokens tokens / $budget_seconds s. Keep context lean (grep/head large files). If you near your context limit, write {"status": "partial", "remaining": [...]} to the return file and stop.
- Do not start subagents. If the work needs helpers, list child-task requests (role, title, scope, budget) in your return.
- Finish by writing your result JSON to the return file and giving the same JSON as your final message.
<!-- packet-footer:end -->
