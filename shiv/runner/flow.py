"""The flow state machine and gate rules. No LLM decides whether work passes.

Stages: plan -> build -> test -> validate -> evaluate -> integrate.
- Every gate names the candidate it judged (a git commit) and its source. The test gate and the
  mutation part of evaluate can only be written by the runner from an actual execution
  (source="runner"); a person or agent cannot record them by hand.
- Independence: the test gate belongs to a tester task, the validate gate to a validator task;
  neither may be the build task or anything the build side requested.
- Moving forward needs the current stage's gate (test and validate must be "pass").
- Moving back (rework) drops the gates of that stage and every later one.
- integrate needs test=pass, validate=pass and evaluate recorded, all for the SAME candidate, plus
  an existing Claude-Codex agreement record (or owner disposition) file.
- Budgets: tasks reserve budget at admission (atomic, see Store.add_task); observed usage over the
  run limit blocks new tasks. Hard limits exist only for runner subprocesses (Codex, tests);
  Claude subagent usage is observed after the fact.
"""
from __future__ import annotations

from pathlib import Path

STAGES = ["plan", "build", "test", "validate", "evaluate", "integrate"]
GATE_ROLE = {"plan": {"orchestrator", "architect"}, "build": {"coder"}, "test": {"tester"},
             "validate": {"validator"}, "evaluate": {"evaluator"}}
RUNNER_ONLY = {"test", "evaluate"}
MUST_PASS = {"test", "validate"}
VERDICTS = {"pass", "fail", "info"}


class FlowError(Exception):
    pass


def _build_side(store, run_id):
    """Coder task ids plus every task they requested (transitively)."""
    tasks = store.tasks(run_id)
    side = {t["id"] for t in tasks if t["role"] == "coder"}
    changed = True
    while changed:
        changed = False
        for t in tasks:
            if t["id"] not in side and (t["parent"] in side or t["requested_by"] in side):
                side.add(t["id"])
                changed = True
    return side


def record_gate(store, run_id, stage, verdict, actor_task, evidence, candidate, source="manual"):
    if stage not in GATE_ROLE:
        raise FlowError("no gate for stage %r" % stage)
    if verdict not in VERDICTS:
        raise FlowError("verdict must be one of %s" % sorted(VERDICTS))
    if stage in RUNNER_ONLY and source != "runner":
        raise FlowError("%s gate is written only by the runner from an execution" % stage)
    if stage != "plan" and not candidate:
        raise FlowError("%s gate must name the candidate commit it judged" % stage)
    run = store.run(run_id)
    if run["stage"] != stage:
        raise FlowError("run is at stage %r, not %r" % (run["stage"], stage))
    task = store.task(actor_task)
    if task["run_id"] != run_id:
        raise FlowError("task %s belongs to another run" % actor_task)
    if task["role"] not in GATE_ROLE[stage]:
        raise FlowError("a %s task cannot judge %s (needs %s)"
                        % (task["role"], stage, "/".join(sorted(GATE_ROLE[stage]))))
    if stage in ("test", "validate") and actor_task in _build_side(store, run_id):
        raise FlowError("%s gate cannot come from the build side" % stage)
    if stage in ("validate", "evaluate"):
        test = store.gates(run_id).get("test")
        if not test or test["candidate"] != candidate:
            raise FlowError("%s must judge the candidate the test gate covered" % stage)
    store.put_gate(run_id, stage, verdict, actor_task, task["role"], candidate, source, evidence)
    store.event(run_id, "gate", {"stage": stage, "verdict": verdict, "candidate": candidate,
                                 "source": source, "evidence": evidence},
                task_id=actor_task, actor=task["role"])


def advance(store, run_id, to_stage, actor="orchestrator", agreement=None):
    if to_stage not in STAGES:
        raise FlowError("unknown stage %r" % to_stage)
    run = store.run(run_id)
    cur, nxt = STAGES.index(run["stage"]), STAGES.index(to_stage)
    if nxt <= cur:  # rework
        dropped = STAGES[nxt:]
        store.drop_gates(run_id, dropped)
        store.set_run(run_id, stage=to_stage)
        store.event(run_id, "rework", {"from": run["stage"], "to": to_stage, "dropped_gates": dropped},
                    actor=actor)
        return
    if nxt != cur + 1:
        raise FlowError("cannot skip from %s to %s" % (run["stage"], to_stage))
    gates = store.gates(run_id)
    gate = gates.get(run["stage"])
    if gate is None:
        raise FlowError("no %s gate recorded" % run["stage"])
    if run["stage"] in MUST_PASS and gate["verdict"] != "pass":
        raise FlowError("%s gate is %s, not pass" % (run["stage"], gate["verdict"]))
    data = {"from": run["stage"], "to": to_stage}
    if to_stage == "integrate":
        need = {s: gates.get(s) for s in ("test", "validate", "evaluate")}
        if any(g is None for g in need.values()) or any(
                need[s]["verdict"] != "pass" for s in ("test", "validate")):
            raise FlowError("integrate needs test=pass, validate=pass and an evaluate gate")
        candidates = {g["candidate"] for g in need.values()}
        if len(candidates) != 1:
            raise FlowError("gates cover different candidates: %s" % sorted(candidates))
        if not agreement or not Path(agreement).is_file():
            raise FlowError("integrate needs the agreement / owner-disposition record file")
        data.update(candidate=candidates.pop(), agreement=str(agreement))
    store.set_run(run_id, stage=to_stage)
    store.event(run_id, "stage", data, actor=actor)


def budget_status(store, run_id):
    run = store.run(run_id)
    totals = {"budget_tokens": 0, "seconds": 0.0, "cache_read_tokens": 0}
    per_task, reserved, unlinked, unmeasured = {}, 0, 0, 0
    for t in store.tasks(run_id):
        u = store.task_usage(t["id"])
        per_task[t["id"]] = u
        unlinked += u.get("unlinked_launches", 0)
        unmeasured += u.get("unmeasured_agents", 0)
        totals["budget_tokens"] += u["budget_tokens"]
        totals["seconds"] += u["seconds"]
        totals["cache_read_tokens"] += u["cache_read_tokens"]
        if t["state"] not in ("rejected", "cancelled"):
            reserved += t["budget_tokens"] or 0
    over = []
    if run["budget_tokens"] and totals["budget_tokens"] > run["budget_tokens"]:
        over.append("tokens")
    if run["budget_seconds"] and totals["seconds"] > run["budget_seconds"]:
        over.append("seconds")
    return {"run": run_id, "limits": {"tokens": run["budget_tokens"], "seconds": run["budget_seconds"]},
            "observed": totals, "observed_complete": unlinked == 0 and unmeasured == 0,
            "unlinked_launches": unlinked, "unmeasured_agents": unmeasured,
            "reserved_tokens": reserved, "over": over, "per_task": per_task,
            "enforcement": "reservation at admission + hard kill for runner subprocesses; "
                           "Claude subagent usage observed after the fact"}


def check_can_launch(store, run_id):
    state = store.run(run_id)["state"]
    if state != "active":
        raise FlowError("run %s is %s; no new launches" % (run_id, state))
    status = budget_status(store, run_id)
    if status["over"]:
        store.event(run_id, "budget_block", {"over": status["over"], "observed": status["observed"]})
        raise FlowError("run over budget (%s); no new tasks" % ", ".join(status["over"]))
    return status
