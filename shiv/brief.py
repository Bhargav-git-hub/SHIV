"""Briefs for OpenShiv agents, built from docs/OPERATING_RULES.md and the run record.

  python3 -m shiv.brief task --run R --task T   packet footer for a subagent (rules + its paths, budget)
  python3 -m shiv.brief resume                  what to pick up after a compaction or resume
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path
from string import Template

from shiv.runner.store import RUNS_DIR, Store
from shiv.telemetry.collect import SHIV_HOME

DOC = Path(__file__).resolve().parents[1] / "docs" / "OPERATING_RULES.md"


def footer(store, task_id):
    t = store.task(task_id)
    block = DOC.read_text(encoding="utf-8").split("<!-- packet-footer:start -->")[1]
    block = block.split("<!-- packet-footer:end -->")[0].strip()
    run_dir = RUNS_DIR / t["run_id"]
    text = Template(block).substitute(
        run=t["run_id"], task=task_id, scope=", ".join(t["scope"]) or "none",
        ret=run_dir / "returns" / (task_id + ".json"), scratch=run_dir / "scratch" / task_id,
        budget_tokens=t["budget_tokens"], budget_seconds="%g" % (t["budget_seconds"] or 0))
    from shiv import knowledge
    if knowledge.sources():  # configured: an index must exist and be current (brief refuses otherwise);
        # subagents run on Claude Code, an engine cleared for company data
        text_k, used = knowledge.brief(company=True)
        store.event(t["run_id"], "knowledge_used", {"files": used}, task_id=task_id, actor="runner")
        text += "\n\n" + text_k
    bound = store.events(t["run_id"], "adapter_bound")
    if bound:
        a = bound[-1]["data"]
        text += "\n".join([
            "", "Project %s (adapter %s), base commit %s in %s." % (a["name"], a["file"], a["base_sha"], a["repo"]),
            "Read first, at the base commit (git show %s:<path>): %s." % (a["base_sha"][:12], ", ".join(a["instructions"])),
            "Change only: %s. Never change: %s." % (", ".join(t["scope"]), ", ".join(a["protected"])),
            "The runner runs the stages (%s); a live stage is a draft for the owner, never run by an agent."
            % ", ".join("%s=%s" % (s["name"], s["kind"]) for s in a["stages"])])
    return text


def resume(store):
    lines = ["OpenShiv resume brief: re-read these before acting (docs/OPERATING_RULES.md section 5)."]
    for r in store.runs():
        if r["state"] == "active":
            lines.append("- active run %s '%s' at stage %s; ids: %s; record: python3 -m shiv.runner show --run %s"
                         % (r["id"], r["title"], r["stage"], RUNS_DIR / r["id"] / "ids.env", r["id"]))
    from shiv import knowledge
    try:
        k = knowledge.check()
        if k["changed"] or k["removed"] or k["missing_required"]:
            lines.append("- knowledge changed since %s: %d changed, %d removed, %d required missing; "
                         "rebuild with python3 -m shiv.knowledge build"
                         % (k["built"], len(k["changed"]), len(k["removed"]), len(k["missing_required"])))
        if k["stale_markers"]:
            lines.append("- knowledge with dated facts 60+ days old (re-verify before use): %d files"
                         % len(k["stale_markers"]))
    except knowledge.KnowledgeError:
        pass
    from shiv import publish
    try:
        st = publish.status()
    except (RuntimeError, OSError):
        st = {}
    if st.get("publish_copy"):
        waiting = ["changed since the last sync (check it before pushing)"] if st.get("copy_changed_since_sync") else []
        if st.get("unsynced_commits"):
            waiting.append("%d commits not synced (python3 -m shiv.publish sync)" % st["unsynced_commits"])
        if st.get("not_pushed"):
            waiting.append("%d sync commits not pushed (the owner pushes every other week)" % st["not_pushed"])
        if waiting:
            lines.append("- publish copy %s: %s" % (st["publish_copy"], "; ".join(waiting)))
    checkpoints = sorted((SHIV_HOME / "records").glob("*/CHECKPOINT.md"),
                         key=lambda p: p.stat().st_mtime, reverse=True)[:3]
    lines += ["- checkpoint: %s" % p for p in checkpoints]
    if len(lines) == 1:
        lines.append("- no active runs or checkpoints")
    return "\n".join(lines)


def main(argv=None):
    ap = argparse.ArgumentParser(prog="shiv.brief")
    sub = ap.add_subparsers(dest="cmd", required=True)
    t = sub.add_parser("task")
    t.add_argument("--run", required=True)
    t.add_argument("--task", required=True)
    sub.add_parser("resume")
    a = ap.parse_args(argv)
    store = Store()
    if a.cmd == "task" and store.task(a.task)["run_id"] != a.run:
        print("task %s is not in run %s" % (a.task, a.run), file=sys.stderr)
        return 2
    print(footer(store, a.task) if a.cmd == "task" else resume(store))
    return 0


if __name__ == "__main__":
    sys.exit(main())
