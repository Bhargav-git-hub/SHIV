"""OpenShiv runner CLI: the orchestrator records and checks every step of a run here.

  python3 -m shiv.runner run-new --title T --workspace DIR --budget-tokens N --budget-seconds S
  python3 -m shiv.runner task-add --run R --role coder --title T [--parent P --requested-by P]
                                  --scope PATH ... [--depends-on ID ...] --budget-tokens N
                                  --budget-seconds S
  python3 -m shiv.runner task-state --task T --state launched --agent-id A [--session S] | --state done|failed|cancelled
  python3 -m shiv.runner gate --run R --stage plan|build|validate --verdict pass|fail|info
                              --task T --candidate COMMIT --evidence TEXT
  python3 -m shiv.runner advance --run R --stage S [--agreement FILE]
  python3 -m shiv.runner codex --run R --task T --prompt FILE --workdir DIR --timeout S
  python3 -m shiv.runner codex-patch --run R --task T --prompt FILE --worktree DIR --timeout S
  python3 -m shiv.runner freeze --run R --task T --suite-dir DIR
  python3 -m shiv.runner test --run R --task T --repo DIR --commit C --timeout S
  python3 -m shiv.runner mutate --run R --task T --repo DIR --commit C --target FILE [--limit N]
  python3 -m shiv.runner budget --run R  |  show --run R  |  list
Project adapters (docs/ADAPTERS.md):
  python3 -m shiv.runner run-new --title T --adapter FILE --budget-tokens N --budget-seconds S
  python3 -m shiv.runner stage --run R --task T --name STAGE --commit C [--input FOLDER] [--timeout S]
  python3 -m shiv.runner worktree --run R --task T --branch NAME   |   worktree-remove --run R --path P
  python3 -m shiv.runner replay-accept --run R --stage NAME --candidate C --inputs ID ... --reason TEXT
Prints JSON. Exit 2 on a refused step (flow, budget or freeze rule).
"""
from __future__ import annotations

import argparse
import contextlib
import fcntl
import hashlib
import json
import os
import shutil
import stat
import sys
import tempfile
from pathlib import Path

from shiv import adapter as adapters
from shiv.runner import flow, mutate, procs, stages
from shiv.runner.requests import _is_number, validate_request
from shiv.runner.store import RUNS_DIR, BudgetError, Store

# Org tree: Shiv (CEO, depth 0) -> directors (1) -> managers (2) -> engineers (3).
# A director owns one function; everyone below a director works in that same function, so the
# quality, validation and evaluation chains never report into engineering.
MAX_DEPTH = 3
RANKS = {0: "ceo", 1: "director", 2: "manager", 3: "engineer"}
FUNCTIONS = {"architect", "coder", "tester", "validator", "evaluator"}
ROLES = FUNCTIONS | {"orchestrator"}
MAX_REPORTS = 5  # span of control per parent


def cmd_task_add(store, a):
    flow.check_can_launch(store, a.run)
    if a.role not in ROLES:
        raise flow.FlowError("unknown role %s" % a.role)
    tasks = store.tasks(a.run)
    ceo = next((t for t in tasks if t["role"] == "orchestrator"), None)
    parent_id = a.parent
    if a.role == "orchestrator":
        if a.parent or a.depends_on or ceo:
            raise flow.FlowError("a run has exactly one CEO task (orchestrator), at the top, "
                                 "with no dependencies")
        # The CEO is every director's parent, so it must be well-formed itself.
        bad = [f for f in ("budget_tokens", "budget_seconds")
               if not _is_number(getattr(a, f)) or getattr(a, f) <= 0]
        if not a.scope or bad:
            raise flow.FlowError("the CEO needs a scope and budgets above 0 (bad: %s)"
                                 % ", ".join(bad + ([] if a.scope else ["scope"])))
        ad = bound(store, a.run)
        if ad:
            bad = [p for p in a.scope if not adapters.in_scope(adapters.rel(p, "scope"), ad["write_scope"])
                   or adapters.in_scope(p, ad["protected"])]
            if bad:
                raise flow.FlowError("CEO scope outside the adapter's write_scope or protected: %s"
                                     % ", ".join(bad))
        depth = 0
    else:
        if ceo is None:
            raise flow.FlowError("admit the CEO (orchestrator) task first")
        parent_id = a.parent or ceo["id"]  # directors report to the CEO
        parent = store.task(parent_id)
        if parent["run_id"] != a.run:
            raise flow.FlowError("parent %s belongs to another run" % parent_id)
        depth = parent["depth"] + 1
        if parent["role"] != "orchestrator" and a.role != parent["role"]:
            raise flow.FlowError("a %s cannot report to a %s: below a director everyone stays in "
                                 "the director's function" % (a.role, parent["role"]))
        # Readable precheck (scope, depth, budgets, sibling dependencies); the store's reservation
        # below stays the atomic guard.
        codes = validate_request(
            {k: parent[k] for k in ("id", "depth", "scope", "budget_tokens", "budget_seconds")},
            {k: getattr(a, k) for k in ("role", "title", "scope", "depends_on", "budget_tokens",
                                        "budget_seconds")},
            [{k: t[k] for k in ("id", "state", "budget_tokens", "budget_seconds")}
             for t in tasks if t["parent"] == parent_id],
            max_depth=MAX_DEPTH)
        if codes:
            raise flow.FlowError("request refused: " + ", ".join(codes))
    tid = store.add_task(a.run, a.role, a.title, parent=parent_id,
                         requested_by=a.requested_by or (ceo["id"] if ceo and a.role != "orchestrator" else None),
                         depth=depth, scope=a.scope, depends_on=a.depends_on,
                         budget_tokens=a.budget_tokens, budget_seconds=a.budget_seconds,
                         state="admitted", max_reports=MAX_REPORTS)
    return {"task": tid, "depth": depth, "rank": RANKS[depth], "tag": "shiv:" + tid}


def bound(store, run_id, mutating=True):
    """The run's adapter, or None. A mutating step refuses if the adapter file changed."""
    ev = store.events(run_id, "adapter_bound")
    if not ev:
        return None
    a = ev[-1]["data"]
    if mutating and procs.sha256_file(a["file"]) != a["sha256"]:
        raise flow.FlowError("the adapter file changed since the run was created")
    return a


def cmd_run_new(store, a):
    if not a.adapter and not a.workspace:
        raise flow.FlowError("run-new needs --workspace or --adapter")
    ad = adapters.load(a.adapter) if a.adapter else None
    run = store.new_run(a.title, ad["records"] if ad else a.workspace, a.budget_tokens, a.budget_seconds)
    if ad:
        store.event(run, "adapter_bound", ad, actor="runner")
    return {"run": run, "adapter": ad and {k: ad[k] for k in ("name", "base_sha", "sha256")}}


def cmd_stage(store, a):
    ad = bound(store, a.run)
    if ad is None:
        raise flow.FlowError("run %s has no adapter" % a.run)
    st = next((s for s in ad["stages"] if s["name"] == a.name), None)
    if st is None:
        raise flow.FlowError("no stage %r in adapter %s" % (a.name, ad["name"]))
    task = store.task(a.task)
    if task["run_id"] != a.run:
        raise flow.FlowError("task %s belongs to another run" % a.task)
    if a.input and st["kind"] != "replay":
        raise flow.FlowError("--input is for replay stages")
    sha = stages.check_candidate(ad, a.commit)
    ident = {"candidate": sha, "base_sha": ad["base_sha"], "adapter_sha256": ad["sha256"],
             "pythons": [p["version"] for p in ad["pythons"]]}
    launch = store.event(a.run, "stage_launched", dict(ident, stage=st["name"]), task_id=a.task, actor="runner")
    if st["kind"] == "live":
        gates = {k: v for k, v in store.gates(a.run).items() if v["candidate"] == sha}
        path = stages.live_draft(a.run, ad, st, sha, gates)
        store.event(a.run, "live_draft", dict(ident, path=str(path), stage=st["name"], launch=launch),
                    task_id=a.task, actor="runner")
        return {"draft": str(path), "runs": "nothing (owner-run)"}
    if st["kind"] == "offline":
        res = stages.offline(a.run, ad, sha, a.timeout)
        if sha != ad["base_sha"]:
            lost = stages.fewer_tests(stages.offline(a.run, ad, ad["base_sha"], a.timeout), res)
            res["fewer_tests_than_base"] = lost
            res["ok"] = res["ok"] and not lost
        verdict = "pass" if res["ok"] else "fail"
    else:
        res = stages.replay(a.run, ad, st, sha, a.timeout, extra_input=a.input)
        verdict = res["verdict"]
    evidence = dict(ident, **res)
    name = "adapter:" + st["name"] + (":capture" if a.input else "")
    store.put_gate(a.run, name, verdict, a.task, task["role"], sha, "runner", evidence)
    store.event(a.run, "gate", {"stage": name, "verdict": verdict, "candidate": sha, "source": "runner",
                                "evidence": evidence, "launch": launch}, task_id=a.task, actor="runner")
    return {"gate": name, "verdict": verdict, "evidence": evidence}


def cmd_worktree(store, a):
    ad = bound(store, a.run)
    if ad is None:
        raise flow.FlowError("run %s has no adapter" % a.run)
    task = store.task(a.task)
    if task["run_id"] != a.run:
        raise flow.FlowError("task %s belongs to another run" % a.task)
    wt = stages.make_worktree(ad, a.branch, a.task)
    store.event(a.run, "worktree_created", wt, task_id=a.task, actor="runner")
    return wt


def cmd_worktree_remove(store, a):
    ad = bound(store, a.run)
    made = {e["data"]["path"] for e in store.events(a.run, "worktree_created")}
    path = str(Path(a.path).resolve())
    if ad is None or path not in made:
        raise flow.FlowError("%s is not a worktree this run created" % a.path)
    with worktree_lock(a.run, path):
        stages.remove_worktree(ad, path)
    store.event(a.run, "worktree_removed", {"path": path}, actor="runner")
    return {"removed": path}


def cmd_replay_accept(store, a):
    """Owner-only: the listed replay output changes are intended for this candidate."""
    ad = bound(store, a.run)
    g = store.gates(a.run).get("adapter:" + a.stage)
    if not ad or not g or g["candidate"] != a.candidate or g["verdict"] != "changed":
        raise flow.FlowError("no 'changed' replay gate for %s on %s" % (a.stage, a.candidate))
    ev = json.loads(g["evidence"])
    if sorted(a.inputs) != sorted(ev["changed"]):
        raise flow.FlowError("accept exactly the changed inputs: %s" % ", ".join(sorted(ev["changed"])))
    if not a.reason.strip():
        raise flow.FlowError("give a reason")
    rec = {"stage": a.stage, "candidate": a.candidate, "inputs": sorted(a.inputs), "reason": a.reason,
           "evidence": stages._digest(ev)}
    store.event(a.run, "replay_accepted", rec, actor="owner")
    return rec


def cmd_advance(store, a):
    if a.stage == "integrate":
        ad = bound(store, a.run)
        if ad:
            test = store.gates(a.run).get("test")
            if not test:
                raise flow.FlowError("integrate needs a test gate")
            ceo = next(t for t in store.tasks(a.run) if t["role"] == "orchestrator")
            gates = store.gates(a.run)
            # The diff must sit inside the CEO's scope and the scope of every task that recorded a
            # required stage gate for this candidate (optional drafts and captures do not count).
            owners = {gates["adapter:" + st["name"]]["actor_task"] for st in ad["stages"]
                      if st["kind"] != "live" and "adapter:" + st["name"] in gates}
            for scope in [ceo["scope"]] + [store.task(t)["scope"] for t in sorted(owners)]:
                stages.integrate_check(store, a.run, ad, test["candidate"], scope)
    flow.advance(store, a.run, a.stage, agreement=a.agreement)
    return {"run": a.run, "stage": a.stage}


def cmd_codex(store, a):
    task = store.task(a.task)
    out_dir = RUNS_DIR / a.run / "codex"
    out_dir.mkdir(parents=True, exist_ok=True)
    n = len(store.events(a.run, "codex_launched")) + 1
    out, log = out_dir / ("out-%d.md" % n), out_dir / ("log-%d.txt" % n)
    store.set_task_state(a.task, "launched", actor="runner",
                         data={"tool": "codex", "prompt_sha256": procs.sha256_file(a.prompt),
                               "workdir": str(a.workdir)})
    launch = store.event(a.run, "codex_launched", {"n": n, "timeout": a.timeout}, task_id=a.task, actor=task["role"])
    res = procs.run_codex(a.prompt, out, log, a.timeout, workdir=a.workdir)
    res.update(out=str(out), log=str(log), launch=launch)  # the launch event's id ties the result to it
    store.event(a.run, "codex_finished", res, task_id=a.task, actor=task["role"])
    store.set_task_state(a.task, "done" if res["ok"] else "failed", actor="runner")
    return res


@contextlib.contextmanager
def worktree_lock(run, path):
    """One runner step at a time per worktree (codex-patch, worktree-remove). Agents or people
    writing the worktree directly are not fenced by it."""
    lock_dir = RUNS_DIR / run / "locks"
    lock_dir.mkdir(parents=True, exist_ok=True)
    with open(lock_dir / (hashlib.sha256(path.encode()).hexdigest()[:16] + ".lock"), "w") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise flow.FlowError("another runner step holds %s" % path)
        yield


def cmd_codex_patch(store, a):
    """Codex as patch author for a coder task: the locked read-only Codex command runs on the prompt
    file, and its answer must hold one ```diff block, which the runner commits in the task's worktree
    (stages.apply_patch). Each call keeps its prompt copy, answer, log and journal in a folder of
    its own."""
    ad = bound(store, a.run)
    task = store.task(a.task)
    if ad is None or task["run_id"] != a.run or task["role"] != "coder":
        raise flow.FlowError("codex-patch needs a coder task of a run with an adapter")
    path = str(Path(a.worktree).resolve())
    made = [e["data"] for e in store.events(a.run, "worktree_created")
            if e["data"]["path"] == path and e["data"]["task"] == a.task]
    if not made or path in {e["data"]["path"] for e in store.events(a.run, "worktree_removed")}:
        raise flow.FlowError("%s is not a live worktree of task %s" % (a.worktree, a.task))
    name, email = (stages.git(ad["repo"], "config", key).stdout.strip() for key in ("user.name", "user.email"))
    if not (name and email):
        raise flow.FlowError("set git user.name and user.email for %s first" % ad["repo"])
    with worktree_lock(a.run, path):
        (RUNS_DIR / a.run / "codex").mkdir(parents=True, exist_ok=True)
        own = Path(tempfile.mkdtemp(prefix="patch-", dir=RUNS_DIR / a.run / "codex"))
        prompt = own / "prompt.txt"
        shutil.copyfile(a.prompt, prompt)  # the bytes Codex is given are the bytes recorded
        n = len(store.events(a.run, "codex_launched")) + 1
        out, log = own / "out.md", own / "log.txt"
        base = stages.git(path, "rev-parse", "--verify", "refs/heads/%s^{commit}" % made[-1]["branch"]).stdout.strip()
        launch = store.event(a.run, "codex_launched", {"n": n, "timeout": a.timeout, "purpose": "patch",
                                                       "dir": str(own), "base": base},
                             task_id=a.task, actor=task["role"])
        res = procs.run_codex(prompt, out, log, a.timeout)
        res.update(out=str(out), log=str(log), launch=launch)
        store.event(a.run, "codex_finished", res, task_id=a.task, actor=task["role"])
        answer = out.read_bytes() if out.exists() else b""
        bound_to = {"n": n, "dir": str(own), "answer_sha256": hashlib.sha256(answer).hexdigest(),
                    "branch": made[-1]["branch"], "base": base}
        try:
            if not res["ok"]:
                raise stages.StageError("Codex did not finish (exit %s)" % res["exit"])
            try:
                patch = procs.extract_diff(answer.decode("utf-8"))
            except (UnicodeDecodeError, ValueError) as exc:
                raise stages.StageError("Codex's answer has no usable diff: %s" % exc)
            done = stages.apply_patch(ad, path, made[-1]["branch"], patch, task["scope"], (name, email),
                                      "Codex patch for task %s: %s\n" % (a.task, task["title"]),
                                      own / "journal.json", expect_base=base)
        except stages.StageError as exc:  # PatchFailed: checked objects joined the repository, landing failed
            kind = "codex_patch_failed" if isinstance(exc, stages.PatchFailed) else "codex_patch_refused"
            store.event(a.run, kind, dict(bound_to, reason=str(exc)), task_id=a.task, actor="runner")
            raise
    done.update(bound_to, patch_sha256=hashlib.sha256(patch.encode()).hexdigest())
    store.event(a.run, "codex_patch", done, task_id=a.task, actor="runner")
    return done


def cmd_freeze(store, a):
    if store.events(a.run, "suite_frozen"):
        raise flow.FlowError("suite already frozen for this run")
    dest = RUNS_DIR / a.run / "suite"
    shutil.copytree(a.suite_dir, dest)
    for p in dest.rglob("*"):
        if p.is_file():
            p.chmod(stat.S_IRUSR | stat.S_IRGRP)
    digest = procs.sha256_tree(dest)
    tests = sorted(procs.expected_tests(dest))
    store.event(a.run, "suite_frozen", {"sha256": digest, "tests": tests, "path": str(dest)},
                task_id=a.task, actor="runner")
    return {"sha256": digest, "tests": len(tests), "path": str(dest)}


def _frozen(store, run_id):
    ev = store.events(run_id, "suite_frozen")
    if not ev:
        raise flow.FlowError("no frozen suite")
    d = ev[-1]["data"]
    if procs.sha256_tree(d["path"]) != d["sha256"]:
        raise flow.FlowError("frozen suite changed since freezing")
    return d


def cmd_test(store, a):
    d = _frozen(store, a.run)
    launch = store.event(a.run, "test_launched", {"commit": a.commit, "suite_sha256": d["sha256"],
                                                  "timeout": a.timeout}, task_id=a.task, actor="runner")
    res = procs.run_suite(a.repo, a.commit, d["path"], a.timeout)
    res.update(commit=a.commit, suite_sha256=d["sha256"], launch=launch)
    store.event(a.run, "test_finished", res, task_id=a.task, actor="runner")
    evidence = {k: res[k] for k in ("ran", "passed", "failed", "missing", "problems", "sandboxed",
                                    "seconds", "suite_sha256")}
    flow.record_gate(store, a.run, "test", "pass" if res["ok"] else "fail", a.task, evidence,
                     candidate=a.commit, source="runner")
    return res


def cmd_mutate(store, a):
    d = _frozen(store, a.run)
    res = mutate.score(a.repo, a.commit, d["path"], a.target, limit=a.limit)
    res.update(commit=a.commit, suite_sha256=d["sha256"], target=a.target)
    store.event(a.run, "mutation_finished", res, task_id=a.task, actor="runner")
    budget = flow.budget_status(store, a.run)
    test = store.gates(a.run).get("test") or {}
    evidence = {"tester_mutation": {k: res.get(k) for k in ("valid", "mutants", "counts", "catch_rate",
                                                             "catch_rate_basis", "survivors")},
                "coder_acceptance": json.loads(test.get("evidence") or "{}"),
                "validator_score": "pending (seeded unsupported claims, phase 4)",
                "cost": {"budget_tokens": budget["observed"]["budget_tokens"],
                         "seconds": budget["observed"]["seconds"]}}
    flow.record_gate(store, a.run, "evaluate", "info" if res.get("valid") else "fail", a.task,
                     evidence, candidate=a.commit, source="runner")
    return res


def main(argv=None):
    ap = argparse.ArgumentParser(prog="shiv.runner")
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("run-new"); s.add_argument("--title", required=True)
    s.add_argument("--workspace"); s.add_argument("--adapter")
    s.add_argument("--budget-tokens", type=int, default=0)
    s.add_argument("--budget-seconds", type=float, default=0)
    s = sub.add_parser("task-add")
    for k in ("--run", "--role", "--title"):
        s.add_argument(k, required=True)
    s.add_argument("--parent"); s.add_argument("--requested-by")
    s.add_argument("--scope", nargs="*", default=[]); s.add_argument("--depends-on", nargs="*", default=[])
    s.add_argument("--budget-tokens", type=int, default=0); s.add_argument("--budget-seconds", type=float, default=0)
    s = sub.add_parser("task-state"); s.add_argument("--task", required=True)
    s.add_argument("--state", required=True); s.add_argument("--agent-id"); s.add_argument("--session")
    s = sub.add_parser("gate")
    for k in ("--run", "--stage", "--verdict", "--task", "--evidence"):
        s.add_argument(k, required=True)
    s.add_argument("--candidate")
    s = sub.add_parser("advance"); s.add_argument("--run", required=True)
    s.add_argument("--stage", required=True); s.add_argument("--agreement")
    s = sub.add_parser("codex")
    for k in ("--run", "--task", "--prompt", "--workdir"):
        s.add_argument(k, required=True)
    s.add_argument("--timeout", type=float, default=900)
    s = sub.add_parser("codex-patch")
    for flag in ("--run", "--task", "--prompt", "--worktree"):
        s.add_argument(flag, required=True)
    s.add_argument("--timeout", type=int, required=True)
    s = sub.add_parser("freeze")
    for k in ("--run", "--task", "--suite-dir"):
        s.add_argument(k, required=True)
    for name in ("test", "mutate"):
        s = sub.add_parser(name)
        for k in ("--run", "--task", "--repo", "--commit"):
            s.add_argument(k, required=True)
        s.add_argument("--timeout", type=float, default=300)
        if name == "mutate":
            s.add_argument("--target", required=True); s.add_argument("--limit", type=int, default=40)
    s = sub.add_parser("stage")
    for k in ("--run", "--task", "--name", "--commit"):
        s.add_argument(k, required=True)
    s.add_argument("--input"); s.add_argument("--timeout", type=float, default=600)
    s = sub.add_parser("worktree")
    for k in ("--run", "--task", "--branch"):
        s.add_argument(k, required=True)
    s = sub.add_parser("worktree-remove")
    for k in ("--run", "--path"):
        s.add_argument(k, required=True)
    s = sub.add_parser("replay-accept")
    for k in ("--run", "--stage", "--candidate", "--reason"):
        s.add_argument(k, required=True)
    s.add_argument("--inputs", nargs="+", required=True)
    for name in ("budget", "show"):
        sub.add_parser(name).add_argument("--run", required=True)
    sub.add_parser("list")
    for p in [ap] + list(sub.choices.values()):
        p.allow_abbrev = False  # an abbreviated option (e.g. --ad) must not slip past the shell gate
    a = ap.parse_args(argv)
    store = Store()
    try:
        run_id = getattr(a, "run", None) or (store.task(a.task)["run_id"] if getattr(a, "task", None) else None)
        procs.CURRENT_RUN = run_id
        if run_id and a.cmd not in ("show", "budget"):
            bound(store, run_id)  # every mutating step refuses after an adapter edit
        if a.cmd == "run-new":
            out = cmd_run_new(store, a)
        elif a.cmd == "stage":
            out = cmd_stage(store, a)
        elif a.cmd == "worktree":
            out = cmd_worktree(store, a)
        elif a.cmd == "worktree-remove":
            out = cmd_worktree_remove(store, a)
        elif a.cmd == "replay-accept":
            out = cmd_replay_accept(store, a)
        elif a.cmd == "task-add":
            out = cmd_task_add(store, a)
        elif a.cmd == "task-state":
            t = store.task(a.task)
            session = a.session or os.environ.get("CLAUDE_CODE_SESSION_ID")
            if a.state == "launched":
                # "<session>/<agent id>" is the only link from a task to its agent's transcript and usage
                if not a.agent_id:
                    raise flow.FlowError("launched needs --agent-id: the runtime agent id of the launch")
                if not session:
                    raise flow.FlowError("launched needs the launching session: run this from the Claude Code "
                                         "session that launched the agent, or pass --session")
                flow.check_can_launch(store, t["run_id"])
            data = {"agent_id": a.agent_id} if a.agent_id else {}
            if a.agent_id and session:
                data["session"] = session
            store.set_task_state(a.task, a.state, actor="orchestrator", data=data)
            out = {"task": a.task, "state": a.state}
        elif a.cmd == "gate":
            flow.record_gate(store, a.run, a.stage, a.verdict, a.task, a.evidence,
                             candidate=a.candidate, source="manual")
            out = {"gate": a.stage, "verdict": a.verdict}
        elif a.cmd == "advance":
            out = cmd_advance(store, a)
        elif a.cmd == "codex":
            out = cmd_codex(store, a)
        elif a.cmd == "codex-patch":
            out = cmd_codex_patch(store, a)
        elif a.cmd == "freeze":
            out = cmd_freeze(store, a)
        elif a.cmd == "test":
            out = cmd_test(store, a)
        elif a.cmd == "mutate":
            out = cmd_mutate(store, a)
        elif a.cmd == "budget":
            out = flow.budget_status(store, a.run)
        elif a.cmd == "show":
            out = {"run": store.run(a.run), "tasks": store.tasks(a.run), "gates": store.gates(a.run),
                   "events": store.events(a.run)}
        else:
            out = store.runs()
    except (flow.FlowError, BudgetError, KeyError, adapters.AdapterError, stages.StageError,
            procs.IsolationError, ValueError) as exc:
        print(json.dumps({"refused": str(exc)}))
        return 2
    print(json.dumps(out, indent=1, default=str))
    return 0


if __name__ == "__main__":
    sys.exit(main())
