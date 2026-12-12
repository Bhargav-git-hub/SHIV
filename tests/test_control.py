"""Monitor control: sign-in, anti-forgery, state-bound actions, and the HTTP checks (temp DB only)."""
import os as _os, tempfile as _tempfile  # every test run uses a throwaway runtime, even run alone
import sys as _sys
if not hasattr(_sys, "_shiv_test_home"):  # one fresh runtime per interpreter; nothing inherited can preset it
    _sys._shiv_test_home = _tempfile.mkdtemp(prefix="shiv-test-home-")
_os.environ["SHIV_HOME"] = _sys._shiv_test_home
import json
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock

from shiv.monitor import control as ctl, server
from shiv.runner import flow, stages, store as store_mod
from shiv.runner.store import Store
from tests import loopback, outside_sandbox


class ControlActions(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        for p in (mock.patch.object(ctl, "SHIV_HOME", root), mock.patch.object(ctl, "RUNS_DIR", root / "runs"),
                  mock.patch.object(store_mod, "RUNS_DIR", root / "runs")):
            p.start()
            self.addCleanup(p.stop)
        self.store = Store(root / "t.db")
        self.addCleanup(self.store.con.close)
        self.c = ctl.Control(store=self.store, code="abc-def-123")
        self.sid, self.csrf = self.c.signin("abc-def-123")
        self.run = self.store.new_run("t", str(root), 0, 0)

    def test_wrong_codes_lock_out_and_csrf_is_required(self):
        c = ctl.Control(store=self.store, code="x")
        for _ in range(ctl.MAX_FAILURES):
            with self.assertRaises(ctl.ControlError):
                c.signin("wrong")
        with self.assertRaisesRegex(ctl.ControlError, "too many"):
            c.signin("x")
        for bad in ("nope", None, ""):
            with self.assertRaisesRegex(ctl.ControlError, "anti-forgery"):
                self.c.act(self.sid, bad, "pause", {"run": self.run})

    def test_pause_blocks_launches_and_resume_allows_them(self):
        self.c.act(self.sid, self.csrf, "pause", {"run": self.run})
        with self.assertRaisesRegex(flow.FlowError, "paused"):
            flow.check_can_launch(self.store, self.run)
        self.c.act(self.sid, self.csrf, "resume", {"run": self.run})
        flow.check_can_launch(self.store, self.run)
        log = (Path(self.tmp.name) / "monitor-audit.log").read_text()
        self.assertNotIn(self.sid, log)  # the audit never records credentials

    def test_replay_accept_is_bound_to_the_result_shown(self):
        ev = {"changed": {"fx/a": {}}, "base_sha": "b", "adapter_sha256": "a"}
        self.store.put_gate(self.run, "adapter:replay", "changed", "t", "coder", "cand", "runner", ev)
        with self.assertRaisesRegex(ctl.ControlError, "changed since it was shown"):
            self.c.act(self.sid, self.csrf, "replay_accept", {"run": self.run, "stage": "replay", "candidate": "cand",
                                                               "inputs": ["fx/a"], "reason": "ok", "evidence": "stale"})
        out = self.c.act(self.sid, self.csrf, "replay_accept", {"run": self.run, "stage": "replay", "candidate": "cand",
                                                                 "inputs": ["fx/a"], "reason": "ok",
                                                                 "evidence": stages._digest(ev)})
        self.assertEqual(out["inputs"], ["fx/a"])

    def test_attach_session_links_an_older_launch_only_to_an_existing_record(self):
        from shiv.telemetry import collect
        collect._open(self.store.db).close()  # the telemetry table, as the collector creates it
        task = self.store.add_task(self.run, "coder", "t", scope=["x"], budget_tokens=10, budget_seconds=10,
                                   state="admitted")
        self.store.set_task_state(task, "launched", actor="orchestrator", data={"agent_id": "aaa1"})  # no session
        cols = [r[1] for r in self.store.con.execute("PRAGMA table_info(agents)")]
        row = dict.fromkeys(cols)
        row.update(id="sess-0001/aaa1", session="sess-0001", output_tokens=5)
        self.store.con.execute("INSERT INTO agents (%s) VALUES (%s)" % (",".join(row), ",".join("?" * len(row))),
                               list(row.values()))
        self.assertEqual([u["agent_id"] for u in self.c.state()["unlinked"]], ["aaa1"])
        act = lambda **kw: self.c.act(self.sid, self.csrf, "attach_session", kw)
        with self.assertRaisesRegex(ctl.ControlError, "session id"):
            act(task=task, agent_id="aaa1", session="x y")
        with self.assertRaisesRegex(ctl.ControlError, "waiting for a session"):
            act(task=task, agent_id="zzz9", session="sess-0001")
        with self.assertRaisesRegex(ctl.ControlError, "no transcript record"):
            act(task=task, agent_id="aaa1", session="sess-0002")
        self.assertEqual(self.store.agent_links().get(task, {}).get("rows", []), [])
        row.update(id="sess-0009/aaa1", session="sess-0009")  # the same agent id in another session
        self.store.con.execute("INSERT INTO agents (%s) VALUES (%s)" % (",".join(row), ",".join("?" * len(row))),
                               list(row.values()))
        with self.assertRaisesRegex(ctl.ControlError, "appears in 2 sessions"):
            act(task=task, agent_id="aaa1", session="sess-0001")
        self.store.con.execute("DELETE FROM agents WHERE id='sess-0009/aaa1'")
        self.store.set_task_state(task, "launched", actor="orchestrator", data={"agent_id": "aaa1"})  # recorded twice
        self.assertEqual(len(self.c.state()["unlinked"]), 1)
        act(task=task, agent_id="aaa1", session="sess-0001")
        self.assertEqual([r["id"] for r in self.store.agent_links()[task]["rows"]], ["sess-0001/aaa1"])
        self.assertEqual(self.c.state()["unlinked"], [])
        with self.assertRaisesRegex(ctl.ControlError, "waiting for a session"):  # recorded once
            act(task=task, agent_id="aaa1", session="sess-0001")
        log = (Path(self.tmp.name) / "monitor-audit.log").read_text()
        self.assertIn('"action": "attach_session", "target": "%s", "outcome": "ok"' % task, log)

    def test_integrate_refuses_a_candidate_the_test_gate_did_not_cover(self):
        self.store.put_gate(self.run, "test", "pass", "t", "tester", "c1", "runner", {})
        with self.assertRaisesRegex(ctl.ControlError, "does not cover"):
            self.c.act(self.sid, self.csrf, "integrate", {"run": self.run, "candidate": "c2", "base": "b"})

    def test_stop_refuses_processes_the_runner_did_not_launch(self):
        with self.assertRaises(ctl.ControlError):
            self.c.act(self.sid, self.csrf, "stop", {"pid": 1})


@outside_sandbox("a localhost socket", loopback)
class ControlHTTP(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        p = mock.patch.object(ctl, "SHIV_HOME", Path(self.tmp.name))
        p.start()
        self.addCleanup(p.stop)
        self.ctl = ctl.Control(db=str(Path(self.tmp.name) / "t.db"), code="good-code")
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), server.make_handler(str(Path(self.tmp.name) / "t.db"),
                                                                             "TOK", 0, self.ctl))
        self.port = self.srv.server_address[1]
        self.srv.RequestHandlerClass = server.make_handler(str(Path(self.tmp.name) / "t.db"), "TOK", self.port, self.ctl)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.addCleanup(self.srv.shutdown)

    def post(self, path, body, origin=True, token="TOK", ctype="application/json", cookie=None, csrf=None):
        headers = {"Content-Type": ctype, "X-Shiv-Token": token}
        if origin:
            headers["Origin"] = "http://127.0.0.1:%d" % self.port
        if cookie:
            headers["Cookie"] = cookie
        if csrf:
            headers["X-Shiv-CSRF"] = csrf
        req = urllib.request.Request("http://127.0.0.1:%d%s" % (self.port, path), json.dumps(body).encode(), headers)
        try:
            with urllib.request.urlopen(req) as r:
                return r.status, dict(r.headers), json.loads(r.read())
        except urllib.error.HTTPError as e:
            return e.code, dict(e.headers), json.loads(e.read() or b"{}")

    def test_signin_sets_a_strict_cookie_and_actions_need_it(self):
        self.assertEqual(self.post("/api/control/signin", {"code": "good-code"}, origin=False)[0], 403)
        self.assertEqual(self.post("/api/control/signin", {"code": "good-code"}, token="x")[0], 403)
        self.assertEqual(self.post("/api/control/signin", {"code": "good-code"}, ctype="text/plain")[0], 415)
        code, headers, body = self.post("/api/control/signin", {"code": "good-code"})
        self.assertEqual(code, 200)
        cookie = headers["Set-Cookie"]
        self.assertIn("HttpOnly", cookie)
        self.assertIn("SameSite=Strict", cookie)
        sid = cookie.split(";")[0]
        self.assertEqual(self.post("/api/control/state", {}, cookie=sid)[0], 400)  # no anti-forgery value
        self.assertEqual(self.post("/api/control/act/pause", {"run": "x"}, cookie=sid)[0], 400)
        self.assertEqual(self.post("/api/control/state", {}, cookie=sid, csrf=body["csrf"])[0], 200)


if __name__ == "__main__":
    unittest.main()


class WallsStatus(unittest.TestCase):
    def test_only_named_and_present_gates_count(self):
        from shiv.monitor.control import walls_status
        with tempfile.TemporaryDirectory() as d:
            new, old, managed = Path(d) / "OpenShiv", Path(d) / "AgentShiv", Path(d) / "managed.json"
            args = dict(managed=str(managed), new=str(new), old=str(old))

            def name(folder, gates=("bash_gate.py", "mcp_gate.py")):
                matcher = {"bash_gate.py": "Bash", "mcp_gate.py": "mcp__.*"}
                managed.write_text(json.dumps({"hooks": {"PreToolUse": [
                    {"matcher": matcher[g], "hooks": [{"type": "command", "command": "/usr/bin/python3",
                                                         "args": ["-I", "%s/%s" % (folder, g)]}]}
                    for g in gates]}}))

            def files(folder):
                folder.mkdir(exist_ok=True)
                for g in ("bash_gate.py", "mcp_gate.py"):
                    (folder / g).write_text("#")
            self.assertEqual(walls_status(**args)["state"], "not installed")
            new.mkdir()
            self.assertEqual(walls_status(**args), {"installed": False, "state": "staged, not installed"})
            managed.write_text(json.dumps({"note": str(new)}))  # a mention is not a hook
            self.assertFalse(walls_status(**args)["installed"])
            files(old)
            name(old, gates=("bash_gate.py",))  # one gate only
            self.assertFalse(walls_status(**args)["installed"])
            name(old)
            self.assertEqual(walls_status(**args)["state"], "installed under the former folder; run the installer")
            files(new)
            (new / "installed.json").write_text("{}")
            name(new)
            self.assertEqual(walls_status(**args)["state"], "installed")
            (new / "mcp_gate.py").unlink()  # a hook naming a missing file
            self.assertFalse(walls_status(**args)["installed"])
            files(new)
            managed.write_text(json.dumps({"hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": [{
                "command": "/bin/echo", "args": ["%s/bash_gate.py" % new, "%s/mcp_gate.py" % new]}]}]}}))
            self.assertFalse(walls_status(**args)["installed"])  # one diagnostic hook mentioning both
