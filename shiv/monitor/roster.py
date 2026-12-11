"""OpenShiv's own agents, and nothing else: what the monitor's Agents tab and the desktop
connector show.

- per Shiv run: the Claude subagents launched for its tasks (linked only by the runtime agent id the
  runner recorded at launch; a launch with no single matching record is listed with the reason) and
  the Codex runs its runner started;
- validator trials run through an engine (headless sessions leave no transcript, so Shiv's trial
  records are the source: engine, model, tokens, cost, time);
- engine containment checks (the probes that run before every tool-using launch).
Claude Code sessions that Shiv did not launch are never shown.
"""
from __future__ import annotations

import json

from shiv.runner.store import Store
from shiv.telemetry.collect import SHIV_HOME

TOKENS = ("input_tokens", "output_tokens", "cache_read_tokens", "cache_creation_tokens")


def _all(d):
    vals = [d.get(k) for k in TOKENS]
    return None if all(v is None for v in vals) else sum(v or 0 for v in vals)


def shiv_agents(db=None):
    store = Store(db) if db else Store()
    try:
        links, runs = store.agent_links(), store.runs()
        groups = []
        for run in runs:
            agents = []
            for t in store.tasks(run["id"]):
                linked = links.get(t["id"], {"rows": [], "pending": []})
                for a in linked["rows"]:
                    agents.append({"id": a["id"], "kind": "Claude subagent", "task": t["id"], "task_role": t["role"],
                                   "agent": a["role"], "description": a["description"], "model": a["model"],
                                   "started": a["started"], "ended": a["ended"], "seconds": a["duration_s"],
                                   "output_tokens": a["output_tokens"], "all_tokens": _all(a), "cost_usd": None,
                                   "finished": a["finished"], "link": "launch id",
                                   "status": {1: "done", 0: "not finished"}.get(a["finished"], "unknown")})
                for n, p in enumerate(linked["pending"]):
                    agents.append({"id": "launch-%s-%d" % (t["id"], n), "kind": "Claude launch", "task": t["id"],
                                   "task_role": t["role"], "agent": p["agent_id"], "description": p["why"],
                                   "model": None, "started": p["ts"], "ended": None, "seconds": None,
                                   "output_tokens": None, "all_tokens": None, "cost_usd": None, "finished": None,
                                   "link": "launch event", "status": "no record"})
            for e in store.events(run["id"], "codex_finished"):
                d = e["data"]
                agents.append({"id": "codex-%s" % e["seq"], "kind": "Codex run", "task": e["task_id"],
                               "task_role": "tester", "agent": "codex exec",
                               "description": "Codex run %s" % (d.get("out") or "").rsplit("/", 1)[-1],
                               "model": None, "started": None, "ended": e["ts"], "seconds": d.get("seconds"),
                               "output_tokens": None, "all_tokens": d.get("tokens"), "cost_usd": None,
                               "finished": 1, "link": "runner", "status": "done" if d.get("ok") else "failed"})
            groups.append({"id": run["id"], "title": run["title"], "state": run["state"],
                           "created": run.get("created"), "agents": agents})
    finally:
        store.con.close()
    notes, trials = [], []
    try:
        index = json.loads((SHIV_HOME / "evals" / "trials.json").read_text())
    except OSError:
        index = {}
    except ValueError:
        index = {}
        notes.append("evals/trials.json is unreadable; engine trials are not shown")
    if not isinstance(index, dict):
        index = {}
        notes.append("evals/trials.json is not an object; engine trials are not shown")
    bad_trials = 0
    for tag, t in index.items():
        er = t.get("engine_run") if isinstance(t, dict) else None
        if er is None and isinstance(t, dict):
            continue  # a subagent trial: no engine run to show
        u = er.get("usage") if isinstance(er, dict) else None
        if not isinstance(er, dict) or not isinstance(u if u is not None else {}, dict):
            bad_trials += 1
            continue
        u = u or {}
        total = u.get("total_tokens")
        trials.append({"id": "trial-" + tag, "kind": "engine run", "task": tag, "task_role": "validator",
                       "agent": "%s engine" % er.get("engine"), "description": "validator trial on %s" % t.get("case_id"),
                       "model": er.get("model"), "started": t.get("made"), "ended": None, "seconds": er.get("seconds"),
                       "output_tokens": u.get("output_tokens"),
                       "all_tokens": total if isinstance(total, (int, float)) and not isinstance(total, bool) else _all(u),
                       "cost_usd": er.get("cost_usd"), "finished": 1, "link": "trial record",
                       "status": "done" if er.get("exit") == 0 else "failed"})
    if bad_trials:
        notes.append("evals/trials.json: %d malformed trial record(s) skipped" % bad_trials)
    if trials:
        groups.append({"id": "trials", "title": "Validator trials (engine runs)", "state": "records",
                       "created": min(x["started"] or "" for x in trials), "agents": trials})
    checks, bad = [], 0
    try:
        lines = (SHIV_HOME / "engine-qualifications.jsonl").read_bytes().splitlines()
    except OSError:
        lines = []
    for line in lines:
        try:  # decode and parse per line: one bad line never hides the others
            q = json.loads(line.decode("utf-8"))
        except ValueError:  # includes UnicodeDecodeError
            q = None
        if not isinstance(q, dict) or not isinstance(q.get("passed"), bool) or not isinstance(q.get("profile"), str):
            bad += 1
            continue
        checks.append({"id": "check-%d" % len(checks), "kind": "engine check", "task": q.get("profile"),
                       "task_role": "qualification", "agent": "claude engine",
                       "description": "containment check (%s): %s" % (q.get("profile"), "pass" if q.get("passed") else "FAIL"),
                       "model": None, "started": q.get("at"), "ended": None, "seconds": None, "output_tokens": None,
                       "all_tokens": None, "cost_usd": None, "finished": 1, "link": "check record",
                       "status": "pass" if q.get("passed") else "fail"})
    if bad:
        notes.append("engine-qualifications.jsonl: %d unreadable or incomplete line(s) skipped" % bad)
    if checks:
        groups.append({"id": "checks", "title": "Engine containment checks", "state": "records",
                       "created": checks[0]["started"], "agents": checks})
    every = [a for g in groups for a in g["agents"] if a["kind"] != "Claude launch"]
    unlinked = sum(a["kind"] == "Claude launch" for g in groups for a in g["agents"])

    def known(k):  # None when nothing was measured, so "unknown" never reads as zero
        vals = [a[k] for a in every if a[k] is not None]
        return sum(vals) if vals else None
    return {"basis": "OpenShiv's own agents only: runs' Claude subagents and Codex runs, engine trials and "
                     "checks; Claude Code sessions Shiv did not launch are not shown",
            "notes": notes,
            "total": {"agents": len(every), "unlinked_launches": unlinked,
                      "output_tokens": known("output_tokens"), "all_tokens": known("all_tokens"),
                      "cost_usd": None if known("cost_usd") is None else round(known("cost_usd"), 6),
                      "groups": len(groups)},
            "groups": groups}


def shiv_agent_ids(db=None):
    """Telemetry ids of Claude agents Shiv launched (for filtering raw agent records)."""
    store = Store(db) if db else Store()
    try:
        return {r["id"] for v in store.agent_links().values() for r in v["rows"]}
    finally:
        store.con.close()
