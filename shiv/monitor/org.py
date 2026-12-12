"""Live org chart of OpenShiv's own org (docs/ORG.md): Shiv as CEO, the five standing directors and
every assignment in Shiv's run record, with status, live work and sign-offs.

Sources are Shiv's own records: runs, tasks, gates and events, the Claude subagents linked to a
launch (`Store.agent_links`), and Shiv sessions. A Shiv session is a Claude Code main session whose
working folder is this checkout: its transcript sits in the projects folder named after the checkout
(`project_folder`). The CEO's own live sessions are listed on the CEO. Every member of the org is a
task in the run record (docs/ORG.md), so a subagent of a Shiv session that no launch links to a task is
not part of the org: it is listed apart, in `outside_org`, with the director it should have been a task
under, and never counts toward any team status or count. A Shiv session or outside-org agent is listed
while it was active in the last SESSION_WINDOW_S seconds; an agent marked unfinished stays up to
UNFINISHED_S. For LINK_GRACE_S after it starts, an unlinked agent is "no task link yet", since a
correct launch is recorded just after the agent starts; after that it is a rule break. Other Claude Code sessions never appear, and neither do session titles. Live work
returns tool names, times and counts, never tool inputs or message text.

Status says what was observed, and a task's final state always wins:
  working    activity seen less than WORKING_S seconds ago
  running    started inside a known time limit, no live signal (Codex run, runner stage); unconfirmed
  quiet      no activity signal for more than WORKING_S seconds
  overdue    past its time limit with no result recorded
  no record  launched, but nothing is linked to the launch
  unconfirmed  a result was recorded, but older records do not say which attempt it belongs to
  waiting    requested or admitted, not launched
  done / failed / rejected / cancelled   the task's final state
The CEO is working while a Shiv session's transcript was written less than WORKING_S seconds ago;
otherwise the rules above apply to its own actions and assignments, and a CEO those leave offline is
quiet while a Shiv session is still listed. The CEO and directors also carry a team status: team
working, open work or offline.
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import re
import threading
import time
from datetime import datetime

from shiv.runner.store import OWNER_ACTOR, Store
from shiv.telemetry.collect import REPO_ROOT

WORKING_S = 120          # activity this recent counts as working
LINK_GRACE_S = 120       # time a correct launch needs to record its task link
STAGE_QUIET_S = 600      # a runner stage without a gate this long after launch is quiet
CODEX_GRACE_S = 60       # Codex is killed at its limit; allow this before calling it overdue
TAIL_BYTES = 65536
SESSION_WINDOW_S = 900   # a Shiv session or outside-org agent active this recently is listed
UNFINISHED_S = 6 * 3600  # an outside-org agent with no recorded finish, quiet this long, is taken as abandoned
CHECKOUT = REPO_ROOT     # the OpenShiv checkout; tests point it elsewhere
FUNCTIONS = (  # (function, role, title) in docs/ORG.md order
    ("architecture", "architect", "Director of Architecture"),
    ("engineering", "coder", "Director of Engineering"),
    ("quality", "tester", "Director of Quality"),
    ("validation", "validator", "Director of Validation"),
    ("evaluation", "evaluator", "Director of Evaluation"),
)
ROLE_FUNCTION = {role: fn for fn, role, _ in FUNCTIONS}
FINAL = ("done", "failed", "rejected", "cancelled")
WAITING = ("requested", "admitted")
RANK = ("working", "running", "quiet", "overdue", "no record", "unconfirmed")  # most to least alive
SIGNOFF_STAGES = ("test", "validate", "evaluate")
TOOL_NAME = re.compile(r"^[A-Za-z0-9_.:-]{1,80}$")


def _ts(value):
    try:
        return datetime.fromisoformat(str(value)).timestamp()
    except (TypeError, ValueError):
        return None


def _iso(epoch, spec="seconds"):
    return None if epoch is None else datetime.fromtimestamp(epoch).astimezone().isoformat(timespec=spec)


def last_tool(path):
    """The last tool call in a transcript tail: {"tool", "at", "open"} or None. Only the tool's name
    and time leave this function; inputs and results are never read into the answer."""
    try:
        with open(path, "rb") as f:
            size = f.seek(0, os.SEEK_END)
            f.seek(max(0, size - TAIL_BYTES))
            lines = f.read().split(b"\n")
    except OSError:
        return None
    if size > TAIL_BYTES:
        lines = lines[1:]  # the first line of a tail is partial
    finished = set()
    for raw in reversed(lines):
        try:
            rec = json.loads(raw)
        except ValueError:
            continue
        msg = rec.get("message") if isinstance(rec, dict) else None
        content = msg.get("content") if isinstance(msg, dict) else None
        if not isinstance(content, list):
            continue
        for part in reversed(content):
            if not isinstance(part, dict):
                continue
            if part.get("type") == "tool_result":
                finished.add(part.get("tool_use_id"))
            elif part.get("type") == "tool_use":
                name = part.get("name")
                return {"tool": name if isinstance(name, str) and TOOL_NAME.match(name) else "tool",
                        "at": rec.get("timestamp") if isinstance(rec.get("timestamp"), str) else None,
                        "open": part.get("id") not in finished}
    return None


def project_folder(path):
    """Claude Code's transcript folder name for a working folder: each non-alphanumeric character becomes "-"."""
    return re.sub(r"[^A-Za-z0-9]", "-", str(path))


def _shiv_rows(con, now):
    """Telemetry rows of Shiv sessions and their subagents whose transcript changed within UNFINISHED_S."""
    if not con.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='agents'").fetchone():
        return []
    cur = con.execute("SELECT * FROM agents WHERE project = ? AND kind IN ('main', 'subagent') AND file_mtime >= ?",
                      (project_folder(CHECKOUT), now - UNFINISHED_S))
    names = [c[0] for c in cur.description]
    return [dict(zip(names, r)) for r in cur.fetchall()]


def _seen(row):
    """The transcript's live write time; None when it is gone, so a moved or deleted one is not listed."""
    try:
        return os.stat(row["transcript"]).st_mtime
    except (OSError, TypeError, KeyError):
        return None


def _session_work(rows, skip, now, deadlines):
    """(Shiv sessions, agents launched outside the org), newest first. skip: agent ids a task links or
    lists as pending, either as the row id "<session>/<agent id>" or as the bare agent id (a launch recorded
    without its session)."""
    sessions, agents = [], []
    for r in rows:
        seen = _seen(r)
        recent = seen is not None and now - seen < SESSION_WINDOW_S
        if r["kind"] == "main" and recent:
            sessions.append(dict(_claude(r, now, deadlines), kind="Shiv session", id=str(r["session"])[:8]))
        elif r["kind"] == "subagent" and r["id"] not in skip \
                and str(r["id"]).partition("/")[2] not in skip and (recent or r.get("finished") == 0):
            e = _claude(r, now, deadlines)
            if e["status"] == "quiet":
                e["reason"] = "finish not recorded; " + e["reason"]
            boss = _director_for(r.get("role"))
            # A correct launch is recorded just after the agent starts; do not call that a rule break yet.
            started = _ts(r.get("started"))
            grace = started is not None and now - started < LINK_GRACE_S
            if grace:
                deadlines.append(started + LINK_GRACE_S)
            agents.append(dict(e, kind="Launched outside the org", session=str(r["session"])[:8], rule_broken=not grace,
                               role=r.get("role"), description=r.get("description"), should_report_to=boss,
                               should_report_reason=None if boss else "not an org role"))
        else:
            continue
        if recent:
            deadlines.append(seen + SESSION_WINDOW_S)  # leaves the list then
    order = lambda e: -(e.get("last_activity") or 0)
    return sorted(sessions, key=order), sorted(agents, key=order)


def _director_for(agent_type):
    """The director owning an agent type's function ("shiv-coder" -> Director of Engineering), else None."""
    role = agent_type[5:] if isinstance(agent_type, str) and agent_type.startswith("shiv-") else None
    return next((title for _, r, title in FUNCTIONS if r == role), None)


def _calls(row):
    try:
        calls = json.loads(row.get("tool_calls") or "{}")
    except (TypeError, ValueError):
        return None
    return sum(v for v in calls.values() if isinstance(v, int)) if isinstance(calls, dict) else None


def _claude(row, now, deadlines):
    """One Claude transcript (a linked subagent, a Shiv session or an outside-org agent) as an executor."""
    tokens = [row.get(k) for k in ("input_tokens", "output_tokens", "cache_creation_tokens")]
    out = {"kind": "Claude subagent", "id": row["id"], "model": row.get("model"),
           "started": row.get("started"), "ended": row.get("ended"), "duration_s": row.get("duration_s"),
           "output_tokens": row.get("output_tokens"),
           "budget_tokens": None if any(t is None for t in tokens) else sum(tokens),
           "tool_calls": _calls(row),
           "live": None}
    if row.get("finished"):
        out.update(status="done", reason="transcript finished", last_activity=_ts(row.get("ended")))
        return out
    try:
        seen = os.stat(row["transcript"]).st_mtime
    except (OSError, TypeError, KeyError):
        seen = row.get("file_mtime")
    out["live"] = last_tool(row.get("transcript")) if row.get("transcript") else None
    out["last_activity"] = seen
    if seen is not None and now - seen < WORKING_S:
        deadlines.append(seen + WORKING_S)
        out.update(status="working", reason="transcript written %ds ago" % max(0, now - seen))
    else:
        out.update(status="quiet", reason="no transcript write for %s" % _ago(now, seen))
    return out


def _dur(s):
    s = max(0, s)
    return "%ds" % s if s < 120 else "%dm" % (s // 60) if s < 7200 else "%.1fh" % (s / 3600)


def _ago(now, then):
    return "an unknown time" if then is None else _dur(now - then)


def _match(events, is_start, is_end, could=lambda start, end: True):
    """[[start, end or None, unsure]]. A result closes the launch whose event id it names ("launch").
    An older result without one closes the only open launch that could have produced it; when several
    could have, it closes none and marks them unsure rather than guess."""
    pairs, open_ = [], []
    for e in events:
        if is_start(e):
            pairs.append([e, None, False])
            open_.append(pairs[-1])
        elif is_end(e):
            ref = e["data"].get("launch")
            pool = [p for p in open_ if p[0]["seq"] == ref] if ref is not None \
                else [p for p in open_ if could(p[0], e)]
            if len(pool) == 1:
                pool[0][1] = e
                open_.remove(pool[0])
            else:
                for p in pool:
                    p[2] = True
    return pairs


UNSURE = "a result was recorded, but the records do not say which attempt it belongs to"


def _paired(events, start_kind, end_kind, now, deadlines, label, default_limit):
    """Launch/result pairs as executors; a launch without its result stays open."""
    out = []
    for i, (s, end, unsure) in enumerate(_match(events, lambda e: e["kind"] == start_kind,
                                                 lambda e: e["kind"] == end_kind)):
        t0, d = _ts(s["ts"]), s["data"]
        limit = d.get("timeout") if isinstance(d.get("timeout"), (int, float)) else default_limit
        ex = {"kind": label, "id": "%s#%d" % (s["task_id"], i + 1), "started": s["ts"], "limit_s": limit,
              "live": None, "last_activity": t0}
        if end:
            e = end["data"]
            ok = e.get("ok", e.get("passed") is not False)
            ex.update(status="done" if ok else "failed", ended=end["ts"], last_activity=_ts(end["ts"]),
                      duration_s=e.get("seconds"), tokens=e.get("tokens"),
                      reason=("finished" if ok else "finished with a failure")
                      + (", timed out" if e.get("timed_out") else ""))
        elif unsure:
            ex.update(status="unconfirmed", reason=UNSURE)
        elif t0 is not None and now - t0 < limit + CODEX_GRACE_S:
            deadlines.append(t0 + limit + CODEX_GRACE_S)
            ex.update(status="running", reason="started %s ago, limit %s, no result yet (unconfirmed)"
                      % (_ago(now, t0), _dur(limit)),
                      live={"tool": label, "at": s["ts"], "open": True})
        else:
            ex.update(status="overdue", reason="no result %s after its limit" % _ago(now, (t0 or now) + limit))
        out.append(ex)
    return out


def _stage_of(e):
    """Stage name of a launch or its result: "adapter:replay:capture" -> "replay"."""
    parts = str(e["data"].get("stage", "")).split(":")
    return parts[1] if parts[0] == "adapter" and len(parts) > 1 else parts[0]


def _stages(events, now, deadlines):
    """Runner stages launched for a task, closed by their gate or, for a live stage, its draft."""
    out = []
    pairs = _match(events, lambda e: e["kind"] == "stage_launched",
                   lambda e: e["kind"] in ("gate", "live_draft"),
                   lambda start, end: _stage_of(start) == _stage_of(end)
                   or (end["kind"] == "live_draft" and not end["data"].get("stage")))
    for i, (s, end, unsure) in enumerate(pairs):
        stage, t0 = s["data"].get("stage"), _ts(s["ts"])
        ex = {"kind": "runner stage", "id": "%s:%s#%d" % (s["task_id"], stage, i + 1), "stage": stage,
              "started": s["ts"], "live": None, "last_activity": t0}
        if end and end["kind"] == "live_draft":
            ex.update(status="done", ended=end["ts"], last_activity=_ts(end["ts"]),
                      reason="live-run draft written; the owner runs it")
        elif end:
            v = end["data"].get("verdict")
            ex.update(status="failed" if v == "fail" else "done", verdict=v, ended=end["ts"],
                      last_activity=_ts(end["ts"]), reason="gate %s: %s" % (stage, v))
        elif unsure:
            ex.update(status="unconfirmed", reason=UNSURE)
        elif t0 is not None and now - t0 < STAGE_QUIET_S:
            deadlines.append(t0 + STAGE_QUIET_S)
            ex.update(status="running", reason="stage started %s ago, no gate yet (unconfirmed)" % _ago(now, t0),
                      live={"tool": "stage " + str(stage), "at": s["ts"], "open": True})
        else:
            ex.update(status="quiet", reason="no gate %s after launch" % _ago(now, t0))
        out.append(ex)
    return out


def _task_status(task, executors):
    """(status, reason, time of the evidence behind it)."""
    updated = _ts(task["updated"])
    if task["state"] in FINAL:
        return task["state"], "task " + task["state"], updated
    live = [e for e in executors if e["status"] in RANK]
    if live:
        best = min(live, key=lambda e: RANK.index(e["status"]))
        return best["status"], best["reason"], best.get("last_activity")
    if task["state"] in WAITING and not executors:
        return "waiting", "task " + task["state"] + ", not launched", updated
    if any(e["status"] in ("done", "failed") for e in executors):
        last = executors[-1]
        return ("waiting", "last executor %s; task still %s" % (last["status"], task["state"]),
                last.get("last_activity"))
    return "no record", "task %s; nothing is linked to the launch" % task["state"], updated


def _team(statuses):
    if "working" in statuses:
        return "team working"
    if any(s not in FINAL for s in statuses):
        return "open work"
    return "offline"


def org_view(db=None, now=None, scope="active"):
    """The org chart data. scope: "active" (runs in state active or paused), "all", or one run id."""
    now = time.time() if now is None else now
    store = Store(db) if db else Store()
    try:
        return _build(store, now, scope)
    finally:
        store.con.close()


def _build(store, now, scope):
    runs = store.runs()
    if scope == "active":
        runs = [r for r in runs if r["state"] in ("active", "paused")]
    elif scope != "all":
        runs = [r for r in runs if r["id"] == scope]
    links = store.agent_links()
    linked = {r["id"] for v in links.values() for r in v["rows"]} \
        | {p.get("agent_id") for v in links.values() for p in v["pending"]}
    deadlines, agents, ceo_tasks, owner_actions, unattributed = [], [], [], [], []
    last_ceo_event = None
    for run in runs:
        tasks = store.tasks(run["id"])
        gates = store.gates(run["id"])
        events = store.events(run["id"])
        by_task = {}
        for e in events:
            by_task.setdefault(e["task_id"], []).append(e)
            if e["actor"] == "orchestrator":
                last_ceo_event = max(last_ceo_event or 0, _ts(e["ts"]) or 0)
            if e["actor"] == OWNER_ACTOR:
                owner_actions.append({"run": run["id"], "task": e["task_id"], "kind": e["kind"], "ts": e["ts"]})
        build = gates.get("build")
        integrated = [e for e in events if e["kind"] == "integrated"]
        claimed = set()
        task_ids = {t["id"] for t in tasks}
        for t in tasks:
            evs = by_task.get(t["id"], [])
            link = links.get(t["id"], {"rows": [], "pending": []})
            executors = [_claude(r, now, deadlines) for r in link["rows"]]
            executors += [{"kind": "Claude launch", "id": "%s:%s" % (t["id"], p.get("agent_id") or "?"),
                           "status": "no record", "reason": p["why"], "started": p.get("ts"), "live": None,
                           "last_activity": _ts(p.get("ts"))} for p in link["pending"]]
            executors += _paired(evs, "codex_launched", "codex_finished", now, deadlines, "Codex run", 900)
            executors += _paired(evs, "test_launched", "test_finished", now, deadlines, "test run", STAGE_QUIET_S)
            executors += _stages(evs, now, deadlines)
            status, reason, status_at = _task_status(t, executors)
            judged = [dict(g, evidence=None) for g in gates.values() if g["actor_task"] == t["id"]]
            claimed.update(g["stage"] for g in judged)
            signoffs = []
            if build and build["actor_task"] == t["id"] and build["candidate"]:
                for stage in SIGNOFF_STAGES:
                    g = gates.get(stage)
                    if g and g["candidate"] == build["candidate"]:
                        signoffs.append({"stage": stage, "verdict": g["verdict"], "by_role": g["actor_role"],
                                         "by_task": g["actor_task"], "source": g["source"], "ts": g["ts"],
                                         "candidate": g["candidate"]})
                        claimed.add(stage)
                for e in integrated:
                    if e["data"].get("candidate") == build["candidate"]:
                        signoffs.append({"stage": "integrate", "verdict": "integrated", "by_role": "orchestrator",
                                         "by_task": e["task_id"], "source": e["actor"], "ts": e["ts"],
                                         "candidate": build["candidate"], "merge": e["data"].get("merge")})
            seen = [x for x in [e.get("last_activity") for e in executors] + [_ts(t["updated"])] if x]
            node = {"id": t["id"], "run": run["id"], "run_title": run["title"], "run_state": run["state"],
                    "role": t["role"], "function": ROLE_FUNCTION.get(t["role"]), "title": t["title"],
                    "depth": t["depth"], "parent": t["parent"] if t["parent"] in task_ids else None,
                    "requested_by": t["requested_by"], "state": t["state"], "status": status, "reason": reason,
                    "status_at": _iso(status_at),
                    "created": t["created"], "updated": t["updated"], "last_activity": _iso(max(seen) if seen else None),
                    "executors": [dict(e, last_activity=_iso(e.get("last_activity"))) for e in executors],
                    "judged": judged, "signoffs": signoffs, "scope": t["scope"], "depends_on": t["depends_on"],
                    "budget": {"tokens": t["budget_tokens"], "seconds": t["budget_seconds"],
                               "used_tokens": _used(executors)}}
            (ceo_tasks if t["role"] == "orchestrator" else agents).append(node)
        built = build["candidate"] if build and build["actor_task"] in task_ids else None
        for e in integrated:
            if not built or e["data"].get("candidate") != built:
                unattributed.append({"run": run["id"], "stage": "integrate", "verdict": "integrated",
                                     "by_role": "orchestrator", "by_task": e["task_id"], "ts": e["ts"],
                                     "candidate": e["data"].get("candidate")})
        for stage, g in gates.items():
            if stage not in claimed:
                unattributed.append({"run": run["id"], "stage": stage, "verdict": g["verdict"],
                                     "by_role": g["actor_role"], "by_task": g["actor_task"], "ts": g["ts"],
                                     "candidate": g["candidate"]})
    directors = []
    for fn, role, title in FUNCTIONS:
        mine = [a for a in agents if a["function"] == fn and (a["depth"] or 0) <= 1]
        team = [a for a in agents if _director_of(a, agents) == fn]
        own = _own(mine)
        directors.append({"id": "director:" + fn, "function": fn, "role": role, "title": title,
                          "status": own[0], "reason": own[1], "last_activity": own[2],
                          "team_status": _team([a["status"] for a in team]),
                          "assignments": [a["id"] for a in mine],
                          "counts": _counts(team)})
    for a in agents:
        fn = _director_of(a, agents)
        a["director"] = "director:" + fn if fn else None
        a["rank"] = "manager" if (a["depth"] or 0) == 2 else "engineer" if (a["depth"] or 0) >= 3 else "assignment"
    sessions, outside = _session_work(_shiv_rows(store.con, now), linked, now, deadlines)
    top = sessions[0] if sessions else None
    ceo_recent = last_ceo_event is not None and now - last_ceo_event < WORKING_S
    if ceo_recent:
        deadlines.append(last_ceo_event + WORKING_S)
    if top and top["status"] == "working":
        own = ("working", "Shiv session %s active %s ago%s" % (
            top["id"], _ago(now, top["last_activity"]), "; last tool " + top["live"]["tool"] if top["live"] else ""),
            _iso(top["last_activity"]))
    elif ceo_recent:
        own = ("working", "Shiv recorded an action %s ago" % _ago(now, last_ceo_event), _iso(last_ceo_event))
    else:
        own = _own(ceo_tasks)
        if own[0] == "offline" and top:
            own = ("quiet", "Shiv session %s last active %s ago" % (top["id"], _ago(now, top["last_activity"])),
                   _iso(top["last_activity"]))
    active_runs = [r for r in runs if r["state"] in ("active", "paused")]
    team = _team([a["status"] for a in agents + ceo_tasks])
    if team == "offline" and active_runs and not (agents or ceo_tasks):
        team = "open work"
    ceo = {"id": "ceo", "name": "Shiv", "title": "CEO", "status": own[0], "reason": own[1], "evidence_at": own[2],
           "team_status": team, "last_activity": _iso(last_ceo_event), "assignments": ceo_tasks,
           "sessions": [dict(e, last_activity=_iso(e["last_activity"])) for e in sessions],
           "runs": [{"id": r["id"], "title": r["title"], "state": r["state"], "stage": r["stage"]} for r in runs],
           "owner_actions": owner_actions[-50:], "counts": _counts(agents)}
    future = [d for d in deadlines if d > now]
    return {"basis": "OpenShiv's own org only: Shiv (CEO) with its live Claude Code sessions (working folder: "
                     "this checkout), its directors and the assignments in its run record. Every member of the org "
                     "is a task. A subagent of a Shiv session that no task links to is not a member: it is listed "
                     "apart as launched outside the org. Other Claude Code sessions and all session titles are "
                     "never shown.",
            "scope": scope, "generated": _iso(now), "working_seconds": WORKING_S,
            "session_window_seconds": SESSION_WINDOW_S,
            # rounded up, so the page never asks before the status has changed
            "next_change": _iso(math.ceil(min(future) * 1000) / 1000, "milliseconds") if future else None,
            "ceo": ceo, "directors": directors, "agents": agents, "unattributed": unattributed,
            "outside_org": [dict(e, last_activity=_iso(e["last_activity"])) for e in outside]}


def _own(tasks):
    """A director's (or the CEO's) own status from its assignments: (status, reason, evidence time)."""
    open_ = [t for t in tasks if t["status"] not in FINAL]
    if not open_:
        last = max((t["status_at"] for t in tasks if t["status_at"]), default=None)
        return ("offline", "no open assignment" if not tasks else "all assignments closed", last)
    best = min(open_, key=lambda t: (RANK + ("waiting",)).index(t["status"])
               if t["status"] in RANK + ("waiting",) else 99)
    return best["status"], best["title"] + ": " + best["reason"], best["status_at"]


def _director_of(a, agents):
    by_id = {x["id"]: x for x in agents}
    seen, cur = set(), a
    while cur.get("parent") in by_id and cur["id"] not in seen and (cur["depth"] or 0) > 1:
        seen.add(cur["id"])
        cur = by_id[cur["parent"]]
    return cur.get("function")


def _counts(tasks):
    out = {}
    for t in tasks:
        out[t["status"]] = out.get(t["status"], 0) + 1
    return out


def _used(executors):
    vals = [e.get("budget_tokens") if e["kind"] == "Claude subagent" else e.get("tokens") for e in executors
            if e["status"] in ("done", "failed") or e["kind"] == "Claude subagent"]
    known = [v for v in vals if isinstance(v, (int, float))]
    return sum(known) if known else None


_REV = {"at": 0.0, "value": None}
_REV_LOCK = threading.Lock()


def revision(db=None, now=None, max_age=1.0):
    """A fingerprint of everything the org view reads; shared by every stream, computed at most once a
    second. Covers runs, tasks, gates, events, the telemetry collect, the transcripts of open linked
    agents and those of recent Shiv sessions and their subagents (their file times change while they work)."""
    now = time.time() if now is None else now
    with _REV_LOCK:
        if _REV["value"] is not None and now - _REV["at"] < max_age and _REV.get("db") == db:
            return _REV["value"]
        store = Store(db) if db else Store()
        try:
            con = store.con
            parts = [
                con.execute("SELECT max(seq) FROM events").fetchone()[0],
                tuple(con.execute("SELECT count(*), max(updated) FROM tasks").fetchone()),
                tuple(con.execute("SELECT count(*), max(ts) FROM gates").fetchone()),
                [tuple(r) for r in con.execute("SELECT id, state, stage FROM runs ORDER BY id")],
            ]
            has_agents = con.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='agents'").fetchone()
            if has_agents:
                parts.append(tuple(con.execute("SELECT count(*), max(collected_at) FROM agents").fetchone()))
                for v in store.agent_links().values():
                    for r in v["rows"]:
                        if not r.get("finished"):
                            try:
                                parts.append(os.stat(r["transcript"]).st_mtime)
                            except (OSError, TypeError, KeyError):
                                parts.append(None)
                parts += [(r["id"], _seen(r)) for r in _shiv_rows(con, now)]
        finally:
            store.con.close()
        value = hashlib.sha256(json.dumps(parts, default=str).encode()).hexdigest()[:16]
        _REV.update(at=now, value=value, db=db)
        return value
