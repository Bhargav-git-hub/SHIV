"""Owner control for the monitor: sign-in, sessions, and the actions the page may take.

Limit (owner decision 2026-12-10): monitor sign-in authenticates possession of local session
credentials. An agent running as the same OS user may obtain those credentials, or affect runner
state and processes through browser state, runtime files, CLI calls or OS signals. The shell gate
covers commands it intercepts that call the monitor's control endpoints.

The sign-in code exists only in the monitor's memory and is printed once to the terminal that
started it. A session lasts 8 hours or until the monitor stops. Every action re-checks the state it
acts on, is recorded as a run event by "owner (monitor)", and is appended to the audit log.
"""
from __future__ import annotations

import argparse
import hashlib
import hmac
import json
import re
import secrets
import threading
import time
from pathlib import Path

from shiv.runner import flow, procs, stages
from shiv.runner.store import OWNER_ACTOR, RUNS_DIR
from shiv.telemetry.collect import SHIV_HOME

SESSION_SECONDS = 8 * 3600
MAX_FAILURES = 5
ACTOR = OWNER_ACTOR


class ControlError(Exception):
    pass


class Control:
    def __init__(self, db=None, code=None, store=None):
        """db: the run database path (one connection per request thread); store: a fixed Store (tests)."""
        self._db, self._fixed, self._local = db, store, threading.local()
        self.code = code or "-".join(secrets.token_hex(3) for _ in range(3))
        self.sessions = {}
        self.failures = 0

    # -- sign-in --------------------------------------------------------------------------------
    @property
    def store(self):
        if self._fixed is not None:
            return self._fixed
        if not hasattr(self._local, "store"):
            from shiv.runner.store import Store
            self._local.store = Store(self._db) if self._db else Store()
        return self._local.store

    def signin(self, code):
        if self.failures >= MAX_FAILURES:
            raise ControlError("too many failed sign-ins; restart the monitor for a new code")
        if not hmac.compare_digest(str(code).encode(), self.code.encode()):
            self.failures += 1
            raise ControlError("wrong code")
        sid, csrf = secrets.token_urlsafe(24), secrets.token_urlsafe(24)
        self.sessions[sid] = {"csrf": csrf, "expires": time.time() + SESSION_SECONDS}
        self.audit(sid, "signin", None, "ok")
        return sid, csrf

    def session(self, sid, csrf):
        """The live session for sid, checked against its anti-forgery value (always required)."""
        s = self.sessions.get(sid or "")
        if not s or s["expires"] < time.time():
            self.sessions.pop(sid or "", None)
            raise ControlError("not signed in")
        if not hmac.compare_digest(str(csrf or "").encode(), s["csrf"].encode()):
            raise ControlError("bad anti-forgery value")
        return s

    def signout(self, sid, csrf):
        self.session(sid, csrf)
        self.sessions.pop(sid, None)
        self.audit(sid, "signout", None, "ok")

    def audit(self, sid, action, target, outcome):
        line = {"at": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "session": hashlib.sha256((sid or "").encode()).hexdigest()[:12],
                "action": action, "target": target, "outcome": outcome}
        log = SHIV_HOME / "monitor-audit.log"
        with open(log, "a", encoding="utf-8") as f:
            f.write(json.dumps(line) + "\n")
        log.chmod(0o600)

    # -- actions ----------------------------------------------------------------------------------
    def act(self, sid, csrf, action, params):
        self.session(sid, csrf)
        fn = getattr(self, "do_" + action, None)
        if fn is None or action.startswith("_"):
            raise ControlError("unknown action %r" % action)
        target = params.get("run") or params.get("task") or params.get("pid")
        try:
            out = fn(**params)
        except (ControlError, flow.FlowError, stages.StageError, ValueError, KeyError, TypeError) as exc:
            self.audit(sid, action, target, "refused: %s" % exc)
            raise ControlError(str(exc))
        self.audit(sid, action, target, "ok")
        return out

    def _run(self, run):
        return self.store.run(run)  # KeyError for an unknown run

    def _set_state(self, run, state, allowed_from):
        was, done = self.store.transition_run(run, allowed_from, state, ACTOR)
        if not done:
            raise ControlError("run %s is %s" % (run, was))
        return {"run": run, "state": state}

    def do_pause(self, run):
        return self._set_state(run, "paused", ("active",))

    def do_resume(self, run):
        return self._set_state(run, "active", ("paused",))

    def do_close(self, run):
        return self._set_state(run, "closed", ("active", "paused"))

    def do_cancel(self, run):
        out = self._set_state(run, "cancelled", ("active", "paused"))
        out["processes"] = []
        for p in procs.live():  # every one attempted; each outcome reported with the committed state
            if p.get("run") != run:
                continue
            try:
                out["processes"].append(procs.stop(p["pid"]))
            except ValueError as exc:  # it exited on its own meanwhile
                out["processes"].append({"pid": p["pid"], "stopped": True, "note": str(exc)})
        return out

    def do_cancel_task(self, task):
        t = self.store.task(task)
        if t["state"] in ("done", "failed", "cancelled", "rejected"):
            raise ControlError("task %s is already %s" % (task, t["state"]))
        self.store.set_task_state(task, "cancelled", actor=ACTOR)
        return {"task": task, "state": "cancelled"}

    def do_stop(self, pid):
        out = procs.stop(int(pid))
        if out.get("run") and not str(out["run"]).startswith("trial:"):
            self.store.event(out["run"], "process_stopped", out, actor=ACTOR)
        return out

    def do_replay_accept(self, run, stage, candidate, inputs, reason, evidence):
        """Bound to the exact result the owner saw: `evidence` is the digest shown on the page."""
        g = self.store.gates(run).get("adapter:" + stage)
        if not g or g["candidate"] != candidate or g["verdict"] != "changed":
            raise ControlError("no 'changed' replay gate for %s on %s" % (stage, candidate))
        ev = json.loads(g["evidence"])
        if stages._digest(ev) != evidence:
            raise ControlError("the replay result changed since it was shown; reload")
        if not isinstance(reason, str) or not reason.strip():
            raise ControlError("give a reason")
        if not isinstance(inputs, list) or sorted(inputs) != sorted(ev["changed"]):
            raise ControlError("accept exactly the changed inputs")
        rec = {"stage": stage, "candidate": candidate, "inputs": sorted(inputs), "reason": reason, "evidence": evidence}
        self.store.event(run, "replay_accepted", rec, actor=ACTOR)
        return rec

    def do_attach_session(self, task, agent_id, session):
        """The owner names the Claude Code session of an older launch that was recorded without one.
        Bound to that launch and to a transcript record that exists for the session and agent id."""
        session = session.strip() if isinstance(session, str) else ""
        if not re.fullmatch(r"[0-9A-Za-z-]{8,64}", session):
            raise ControlError("give the session id: letters, digits and dashes")
        waiting = [x for x in self.store.launches_without_session() if x["task"] == task and x["agent_id"] == agent_id]
        if not waiting:
            raise ControlError("task %s has no launch of agent %s waiting for a session" % (task, agent_id))
        has_agents = self.store.con.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='agents'").fetchone()
        records = [r[0] for r in self.store.con.execute(
            "SELECT id FROM agents WHERE substr(id, -length(?)) = ?", ("/" + agent_id, "/" + agent_id))] if has_agents else []
        if session + "/" + agent_id not in records:
            raise ControlError("no transcript record %s/%s; check the session id" % (session, agent_id))
        if len(records) > 1:  # nothing shows which of them Shiv launched
            raise ControlError("agent id %s appears in %d sessions; it cannot be linked" % (agent_id, len(records)))
        rec = {"agent_id": agent_id, "session": session}
        self.store.event(waiting[0]["run"], "launch_session", rec, task_id=task, actor=ACTOR)
        return rec

    def do_integrate(self, run, candidate, base, note=""):
        """Bound to the candidate and base the owner reviewed; records the owner's disposition."""
        from shiv.runner.__main__ import bound, cmd_advance
        bound(self.store, run)  # the same adapter check the runner CLI makes: refuses an edited adapter
        test = self.store.gates(run).get("test")
        if not test or test["candidate"] != candidate:
            raise ControlError("the test gate does not cover candidate %s" % candidate)
        bound = self.store.events(run, "adapter_bound")
        if bound and bound[-1]["data"]["base_sha"] != base:
            raise ControlError("the run's base is not %s" % base)
        d = RUNS_DIR / run
        d.mkdir(parents=True, exist_ok=True)
        final = d / ("owner-disposition-%s.json" % candidate[:12])
        disp = final.with_suffix(".pending-%s.json" % secrets.token_hex(4))  # final only if the advance succeeds
        disp.write_text(json.dumps({"by": ACTOR, "candidate": candidate, "base": base, "note": note,
                                    "at": time.strftime("%Y-%m-%dT%H:%M:%S%z")}, indent=1))
        try:
            cmd_advance(self.store, argparse.Namespace(run=run, stage="integrate", agreement=str(disp)))
        except Exception:
            disp.unlink(missing_ok=True)
            raise
        disp.replace(final)
        disp = final
        self.store.event(run, "integrated", {"candidate": candidate, "base": base, "disposition": str(disp)}, actor=ACTOR)
        return {"run": run, "integrated": candidate}

    def do_open_vscode(self, run):
        from shiv import vscode
        return vscode.open_run(run, store=self.store)

    # -- views (signed-in) ------------------------------------------------------------------------
    def state(self):
        from shiv import engines, knowledge
        try:
            k = knowledge.check()
            know = {"built": k["built"], "changed": len(k["changed"]), "removed": len(k["removed"]),
                    "stale": len(k["stale_markers"]), "missing_required": k["missing_required"]}
        except knowledge.KnowledgeError as exc:
            know = {"error": str(exc)}
        engs, roles = engines.config()
        from shiv import connectors
        keep = ("service", "server", "read_tools", "other_tools", "headless", "account_match", "age_days",
                "agent_path", "action_policy", "ready_for_agents")
        reader = connectors.reader_status()
        conn = {"rows": [{k: r.get(k) for k in keep} for r in connectors.status()],
                "reader": {k: reader.get(k) for k in ("generated_at", "stale")}}
        drafts = [{"run": r["id"], "path": e["data"]["path"]} for r in self.store.runs()
                  for e in self.store.events(r["id"], "live_draft")]
        decisions = []
        for r in self.store.runs():
            accepted = {(a["data"]["stage"], a["data"]["candidate"], a["data"]["evidence"])
                        for a in self.store.events(r["id"], "replay_accepted")}
            for name, g in self.store.gates(r["id"]).items():
                if name.startswith("adapter:") and g["verdict"] == "changed":
                    ev = json.loads(g["evidence"])
                    if (name[len("adapter:"):], g["candidate"], stages._digest(ev)) in accepted:
                        continue
                    decisions.append({"kind": "replay", "run": r["id"], "stage": name[len("adapter:"):],
                                      "candidate": g["candidate"], "inputs": sorted(ev["changed"]),
                                      "evidence": stages._digest(ev)})
        return {"processes": procs.live(), "drafts": drafts, "decisions": decisions,
                "unlinked": self.store.launches_without_session(), "knowledge": know, "connectors": conn,
                "walls": walls_status(), "engines": {n: {k: e.get(k) for k in ("kind", "data", "model", "tools")}
                                                    for n, e in engs.items()}, "roles": roles}


def walls_status(managed="/Library/Application Support/ClaudeCode/managed-settings.json",
                 new="/Library/Application Support/OpenShiv", old="/Library/Application Support/AgentShiv"):
    """The wall gates managed settings actually name, against the repo copies (Claude Code on macOS
    only). A folder alone, without its record and a managed hook naming it, is not an install."""
    from shiv.telemetry.collect import REPO_ROOT
    try:
        entries = json.loads(Path(managed).read_text()).get("hooks", {}).get("PreToolUse", [])
    except (OSError, ValueError, AttributeError):
        entries = []
    def active(folder):  # each gate run exactly as the installer declares it, and its file present
        want = {"Bash": "bash_gate.py", "mcp__.*": "mcp_gate.py"}
        found = {(e.get("matcher"), h.get("args", [None])[-1]) for e in entries if isinstance(e, dict)
                 for h in e.get("hooks", []) if isinstance(h, dict) and h.get("type") == "command"
                 and h.get("command") == "/usr/bin/python3"
                 and h.get("args") == ["-I", "%s/%s" % (folder, want.get(e.get("matcher"), ""))]}
        return all((m, "%s/%s" % (folder, g)) in found and (Path(folder) / g).is_file() for m, g in want.items())
    if active(new) and (Path(new) / "installed.json").exists():
        wall, state = Path(new), "installed"
    elif active(old):
        wall, state = Path(old), "installed under the former folder; run the installer"
    else:
        return {"installed": False, "state": "staged, not installed" if Path(new).is_dir() else "not installed"}
    out = {"installed": True, "state": state}
    for name in ("bash_gate.py", "mcp_gate.py"):
        a, b = wall / name, REPO_ROOT / "scripts" / name
        out[name] = "same as repo" if a.exists() and b.exists() and a.read_bytes() == b.read_bytes() else "differs"
    return out
