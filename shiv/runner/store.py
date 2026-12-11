"""Run record: runs, tasks, gates and an append-only event log in the Shiv SQLite DB.

Runner events are authoritative for flow (who requested what, what ran, which gate passed).
Transcript telemetry (the `agents` table) only enriches them: a Claude subagent is linked to a task
by the runtime agent id the runner recorded at launch (`task-state --agent-id`), nothing else.
"""
from __future__ import annotations

import json
import sqlite3
import uuid
from datetime import datetime, timezone
from pathlib import Path

from shiv.telemetry.collect import DEFAULT_DB, SHIV_HOME

SCHEMA = """
CREATE TABLE IF NOT EXISTS runs (
  id TEXT PRIMARY KEY, title TEXT, workspace TEXT, created TEXT, stage TEXT, state TEXT,
  budget_tokens INTEGER, budget_seconds REAL);
CREATE TABLE IF NOT EXISTS tasks (
  id TEXT PRIMARY KEY, run_id TEXT, parent TEXT, role TEXT, title TEXT, state TEXT,
  requested_by TEXT, depth INTEGER, scope TEXT, depends_on TEXT, budget_tokens INTEGER,
  budget_seconds REAL, created TEXT, updated TEXT);
CREATE TABLE IF NOT EXISTS gates (
  run_id TEXT, stage TEXT, verdict TEXT, actor_task TEXT, actor_role TEXT, candidate TEXT,
  source TEXT, evidence TEXT, ts TEXT, PRIMARY KEY (run_id, stage));
CREATE UNIQUE INDEX IF NOT EXISTS one_ceo_per_run ON tasks(run_id) WHERE role='orchestrator';
CREATE TABLE IF NOT EXISTS events (
  seq INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT, run_id TEXT, task_id TEXT, kind TEXT,
  actor TEXT, data TEXT);
"""
RUNS_DIR = SHIV_HOME / "runs"


class BudgetError(Exception):
    pass


def now():
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


OWNER_ACTOR = "owner (monitor)"  # the only actor whose launch_session records link an agent


def new_id(prefix):
    return "%s-%s" % (prefix, uuid.uuid4().hex[:8])


class Store:
    def __init__(self, db=DEFAULT_DB):
        Path(db).parent.mkdir(parents=True, exist_ok=True)
        self.db = str(db)
        self.con = sqlite3.connect(self.db, isolation_level=None)  # explicit transactions
        self.con.row_factory = sqlite3.Row
        self.con.executescript(SCHEMA)

    # -- events -----------------------------------------------------------------------------
    def event(self, run_id, kind, data=None, task_id=None, actor=None):
        with self.con:
            cur = self.con.execute(
                "INSERT INTO events (ts, run_id, task_id, kind, actor, data) VALUES (?,?,?,?,?,?)",
                (now(), run_id, task_id, kind, actor, json.dumps(data or {})))
        return cur.lastrowid

    def events(self, run_id, kind=None):
        sql, args = "SELECT * FROM events WHERE run_id=?", [run_id]
        if kind:
            sql += " AND kind=?"
            args.append(kind)
        rows = [dict(r) for r in self.con.execute(sql + " ORDER BY seq", args)]
        for r in rows:
            r["data"] = json.loads(r["data"] or "{}")
        return rows

    # -- runs and tasks ---------------------------------------------------------------------
    def new_run(self, title, workspace, budget_tokens, budget_seconds):
        run_id = new_id("run")
        with self.con:
            self.con.execute("INSERT INTO runs VALUES (?,?,?,?,?,?,?,?)",
                             (run_id, title, workspace, now(), "plan", "active",
                              budget_tokens, budget_seconds))
        (RUNS_DIR / run_id).mkdir(parents=True, exist_ok=True)
        self.event(run_id, "run_created", {"title": title, "workspace": workspace,
                                           "budget_tokens": budget_tokens,
                                           "budget_seconds": budget_seconds})
        return run_id

    def run(self, run_id):
        row = self.con.execute("SELECT * FROM runs WHERE id=?", (run_id,)).fetchone()
        if row is None:
            raise KeyError("no run %s" % run_id)
        return dict(row)

    def runs(self):
        return [dict(r) for r in self.con.execute("SELECT * FROM runs ORDER BY created DESC")]

    def transition_run(self, run_id, allowed_from, to_state, actor, data=None):
        """Change a run's state only if it is still in allowed_from; the change and its event are one
        transaction, so two concurrent transitions cannot both apply."""
        self.con.execute("BEGIN IMMEDIATE")
        try:
            row = self.con.execute("SELECT state FROM runs WHERE id=?", (run_id,)).fetchone()
            if row is None:
                raise KeyError(run_id)
            if row["state"] not in allowed_from:
                self.con.execute("ROLLBACK")
                return row["state"], False
            self.con.execute("UPDATE runs SET state=? WHERE id=? AND state=?", (to_state, run_id, row["state"]))
            self.con.execute("INSERT INTO events (ts, run_id, task_id, kind, actor, data) VALUES (?,?,?,?,?,?)",
                             (now(), run_id, None, "run_" + to_state, actor,
                              json.dumps(dict(data or {}, **{"from": row["state"]}))))
            self.con.execute("COMMIT")
            return row["state"], True
        except Exception:
            self.con.execute("ROLLBACK")
            raise

    def set_run(self, run_id, **fields):
        with self.con:
            for key, value in fields.items():
                if key not in ("stage", "state"):
                    raise ValueError(key)
                self.con.execute("UPDATE runs SET %s=? WHERE id=?" % key, (value, run_id))

    def add_task(self, run_id, role, title, parent=None, requested_by=None, depth=1, scope=(),
                 depends_on=(), budget_tokens=0, budget_seconds=0, state="requested",
                 max_reports=None):
        """Admit a task, atomically: its budget must fit in what its pool has left (the parent's
        budget, or the run's budget for a top-level task), the parent's span of control must have
        room, and a run has at most one CEO (orchestrator) task."""
        task_id = new_id("task")
        active = "state NOT IN ('rejected','cancelled')"
        with self.con:
            self.con.execute("BEGIN IMMEDIATE")
            if role == "orchestrator" and self.con.execute(
                    "SELECT 1 FROM tasks WHERE run_id=? AND role='orchestrator'", (run_id,)).fetchone():
                raise BudgetError("run already has a CEO task")
            if parent is None:
                pool = self.con.execute("SELECT budget_tokens, budget_seconds FROM runs WHERE id=?",
                                        (run_id,)).fetchone()
                used = self.con.execute(
                    "SELECT COALESCE(SUM(budget_tokens),0), COALESCE(SUM(budget_seconds),0), COUNT(*) "
                    "FROM tasks WHERE run_id=? AND parent IS NULL AND " + active, (run_id,)).fetchone()
                pool_name = "run budget"
            else:
                pool = self.con.execute("SELECT budget_tokens, budget_seconds FROM tasks WHERE id=?",
                                        (parent,)).fetchone()
                used = self.con.execute(
                    "SELECT COALESCE(SUM(budget_tokens),0), COALESCE(SUM(budget_seconds),0), COUNT(*) "
                    "FROM tasks WHERE parent=? AND " + active, (parent,)).fetchone()
                pool_name = "parent %s budget" % parent
                if max_reports is not None and used[2] >= max_reports:
                    raise BudgetError("span of control: %s already has %d reports" % (parent, used[2]))
            if pool[0] and used[0] + (budget_tokens or 0) > pool[0]:
                raise BudgetError("token reservation %d + %d exceeds %s %d"
                                  % (used[0], budget_tokens or 0, pool_name, pool[0]))
            if pool[1] and used[1] + (budget_seconds or 0) > pool[1]:
                raise BudgetError("time reservation %s + %s exceeds %s %s"
                                  % (used[1], budget_seconds or 0, pool_name, pool[1]))
            self.con.execute("INSERT INTO tasks VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                             (task_id, run_id, parent, role, title, state, requested_by, depth,
                              json.dumps(list(scope)), json.dumps(list(depends_on)),
                              budget_tokens, budget_seconds, now(), now()))
        self.event(run_id, "task_" + state, {"role": role, "title": title, "parent": parent,
                                              "scope": list(scope), "depth": depth,
                                              "budget_tokens": budget_tokens,
                                              "budget_seconds": budget_seconds},
                   task_id=task_id, actor=requested_by)
        return task_id

    def task(self, task_id):
        row = self.con.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()
        if row is None:
            raise KeyError("no task %s" % task_id)
        return self._task(row)

    def tasks(self, run_id):
        return [self._task(r) for r in
                self.con.execute("SELECT * FROM tasks WHERE run_id=? ORDER BY created", (run_id,))]

    @staticmethod
    def _task(row):
        t = dict(row)
        t["scope"] = json.loads(t["scope"] or "[]")
        t["depends_on"] = json.loads(t["depends_on"] or "[]")
        return t

    def set_task_state(self, task_id, state, actor=None, data=None):
        t = self.task(task_id)
        with self.con:
            self.con.execute("UPDATE tasks SET state=?, updated=? WHERE id=?", (state, now(), task_id))
        self.event(t["run_id"], "task_" + state, data or {}, task_id=task_id, actor=actor)

    # -- gates ------------------------------------------------------------------------------
    def gates(self, run_id):
        return {r["stage"]: dict(r) for r in
                self.con.execute("SELECT * FROM gates WHERE run_id=?", (run_id,))}

    def put_gate(self, run_id, stage, verdict, actor_task, actor_role, candidate, source, evidence):
        with self.con:
            self.con.execute("INSERT OR REPLACE INTO gates VALUES (?,?,?,?,?,?,?,?,?)",
                             (run_id, stage, verdict, actor_task, actor_role, candidate, source,
                              json.dumps(evidence), now()))

    def drop_gates(self, run_id, stages):
        with self.con:
            for stage in stages:
                self.con.execute("DELETE FROM gates WHERE run_id=? AND stage=?", (run_id, stage))

    # -- usage (telemetry enrichment) --------------------------------------------------------
    def agent_links(self):
        """Claude subagents the runner launched: {task_id: {"rows": [agent rows], "pending": [...]}}.
        A launch matches the transcript id "<session>/<agent id>" exactly, using the session recorded at
        launch or, for an older launch recorded without one, the session the owner recorded in the
        monitor (`launch_session` by OWNER_ACTOR; nothing else counts). The row must be claimed by
        exactly one task; anything else stays out of "rows" and is listed in "pending" with the reason."""
        has_agents = self.con.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='agents'").fetchone()
        named = self._owner_sessions()
        links, owners = {}, {}
        for task_id, ts, data in self.con.execute(
                "SELECT task_id, ts, data FROM events WHERE kind='task_launched' ORDER BY seq"):
            d = json.loads(data)
            if d.get("tool") == "codex":  # Codex runs are counted from codex_finished
                continue
            entry = links.setdefault(task_id, {"rows": [], "pending": []})
            aid = d.get("agent_id")
            session = d.get("session") or named.get((task_id, aid))
            rows = []
            if aid and session and has_agents:
                cur = self.con.execute("SELECT * FROM agents WHERE id = ?", (session + "/" + aid,))
                names = [c[0] for c in cur.description]
                rows = [dict(zip(names, r)) for r in cur.fetchall()]
            if rows:
                owners.setdefault(rows[0]["id"], {})[task_id] = rows[0]
            else:
                why = ("launched without a recorded agent id" if not aid else
                       "launch recorded without its session (the owner can record it in Control)" if not session
                       else "no transcript record yet")
                entry["pending"].append({"agent_id": aid, "ts": ts, "why": why})
        for row_id, by_task in owners.items():
            for task_id, row in by_task.items():
                if len(by_task) == 1:
                    links[task_id]["rows"].append(row)
                else:
                    links[task_id]["pending"].append({"agent_id": row_id, "ts": row["started"],
                                                      "why": "agent id recorded by several tasks"})
        return links

    def _owner_sessions(self):
        """{(task, agent id): session} the owner recorded in the monitor for older launches."""
        out = {}
        for task_id, data in self.con.execute(
                "SELECT task_id, data FROM events WHERE kind='launch_session' AND actor=? ORDER BY seq", (OWNER_ACTOR,)):
            d = json.loads(data)
            out[(task_id, d.get("agent_id"))] = d.get("session")
        return out

    def launches_without_session(self):
        """Claude launches recorded with an agent id but no session, and none recorded by the owner since."""
        named, out, listed = self._owner_sessions(), [], set()
        for run_id, task_id, ts, data in self.con.execute(
                "SELECT run_id, task_id, ts, data FROM events WHERE kind='task_launched' ORDER BY seq"):
            d = json.loads(data)
            key = (task_id, d.get("agent_id"))
            if d.get("agent_id") and not d.get("session") and d.get("tool") != "codex" \
                    and key not in named and key not in listed:
                listed.add(key)
                out.append({"run": run_id, "task": task_id, "role": self.task(task_id)["role"],
                            "agent_id": d["agent_id"], "launched": ts})
        return out

    def task_usage(self, task_id):
        """Observed usage of one task: Claude subagents linked to it (task_agents) + Codex runs."""
        usage = {"agents": 0, "input_tokens": 0, "output_tokens": 0, "cache_creation_tokens": 0,
                 "cache_read_tokens": 0, "codex_tokens": 0, "seconds": 0.0}
        linked = self.agent_links().get(task_id, {"rows": [], "pending": []})
        if linked["rows"]:
            usage["link"] = "launch_id"
        if linked["pending"]:
            usage["unlinked_launches"] = len(linked["pending"])
        for r in linked["rows"]:
            usage["agents"] += 1
            if any(r.get(k) is None for k in ("duration_s", "input_tokens", "output_tokens", "cache_creation_tokens",
                                               "cache_read_tokens")):
                usage["unmeasured_agents"] = usage.get("unmeasured_agents", 0) + 1
            for k in ("input_tokens", "output_tokens", "cache_creation_tokens", "cache_read_tokens"):
                usage[k] += r.get(k) or 0
            usage["seconds"] += r.get("duration_s") or 0
        codex = self.con.execute("SELECT kind, data FROM events WHERE task_id=? AND kind IN "
                                 "('codex_launched','codex_finished')", (task_id,)).fetchall()  # one snapshot
        started = sum(k == "codex_launched" for k, _ in codex)
        finished = [json.loads(d) for k, d in codex if k == "codex_finished"]
        if started > len(finished):  # a Codex run still going (or killed) has used tokens nobody has counted yet
            usage["unmeasured_agents"] = usage.get("unmeasured_agents", 0) + started - len(finished)
        for d in finished:
            usage["codex_tokens"] += d.get("tokens") or 0
            usage["seconds"] += d.get("seconds") or 0
        for e in self.con.execute("SELECT data FROM events WHERE task_id=? AND kind IN "
                                  "('test_finished','mutation_finished')", (task_id,)):
            usage["seconds"] += json.loads(e[0]).get("seconds") or 0
        # Budgeted tokens exclude cache reads (cheap, and they dominate long sessions); they are
        # still reported separately.
        usage["budget_tokens"] = (usage["input_tokens"] + usage["output_tokens"]
                                  + usage["cache_creation_tokens"] + usage["codex_tokens"])
        return usage
