import os as _os, tempfile as _tempfile  # every test run uses a throwaway runtime, even run alone
import sys as _sys
if not hasattr(_sys, "_shiv_test_home"):  # one fresh runtime per interpreter; nothing inherited can preset it
    _sys._shiv_test_home = _tempfile.mkdtemp(prefix="shiv-test-home-")
_os.environ["SHIV_HOME"] = _sys._shiv_test_home
import contextlib
import http.client
import json
import os
import select
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from http.cookies import SimpleCookie
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock

from shiv.monitor import control, server
from shiv.runner import flow, procs, stages
from tests import loopback, outside_sandbox, ps_runs


@outside_sandbox("a localhost socket", loopback)
class ControlTests(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(mock.patch.object(control, "SHIV_HOME", self.home))
        self.store = mock.Mock()
        self.ctl = control.Control(code="review-code", store=self.store)
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.make_handler(
            str(self.home / "monitor.db"), "read-token", 0, self.ctl
        ))
        self.addCleanup(self.httpd.server_close)
        self.port = self.httpd.server_port
        self.host = f"127.0.0.1:{self.port}"
        self.set_handler(self.ctl)
        worker = threading.Thread(
            target=self.httpd.serve_forever, kwargs={"poll_interval": 0.01},
            daemon=True,
        )
        worker.start()
        self.addCleanup(worker.join, 3)
        self.addCleanup(self.httpd.shutdown)

    def set_handler(self, ctl):
        self.httpd.RequestHandlerClass = server.make_handler(
            str(self.home / "monitor.db"), "read-token", self.port, ctl
        )

    def post(self, endpoint, body=None, *, cookie=None, csrf=None, headers=None):
        request_headers = {
            "Host": self.host,
            "Origin": "http://" + self.host,
            "X-Shiv-Token": "read-token",
            "Content-Type": "application/json",
        }
        if cookie is not None:
            request_headers["Cookie"] = cookie
        if csrf is not None:
            request_headers["X-Shiv-CSRF"] = csrf
        request_headers.update(headers or {})
        if not isinstance(body, bytes):
            body = json.dumps({} if body is None else body).encode()
        with contextlib.closing(
            http.client.HTTPConnection("127.0.0.1", self.port, timeout=3)
        ) as conn:
            conn.request("POST", "/api/control/" + endpoint, body, request_headers)
            response = conn.getresponse()
            return (
                response.status,
                json.loads(response.read()),
                response.getheader("Set-Cookie", ""),
            )

    def signin(self):
        status, body, header = self.post("signin", {"code": "review-code"})
        self.assertEqual(status, 200, body)
        cookie = SimpleCookie(header)["shiv_ctl"]
        self.assertTrue(cookie["httponly"])
        self.assertEqual(cookie["samesite"].lower(), "strict")
        return f"shiv_ctl={cookie.value}", body["csrf"]

    def assert_client_error(self, result):
        status, body, _ = result
        self.assertTrue(400 <= status < 500, (status, body))

    def test_transport_checks_and_read_only_mode(self):
        for headers in (
            {"Host": "example.invalid", "Origin": "http://example.invalid"},
            {"Origin": "https://example.invalid"},
            {"X-Shiv-Token": ""},
        ):
            with self.subTest(headers=headers):
                self.assertEqual(
                    self.post("signin", {"code": "review-code"}, headers=headers)[0],
                    403,
                )
        self.set_handler(None)
        self.assertEqual(self.post("signin", {"code": "review-code"})[0], 404)

    def test_owner_action_requires_a_live_session_and_its_own_csrf(self):
        self.assert_client_error(self.post("signin", {"code": "wrong"}))
        cookie, csrf = self.signin()
        _, other_csrf = self.signin()
        with mock.patch.object(
            procs, "stop", return_value={"pid": 123, "run": "r", "stopped": True}
        ) as stop:
            for sent_cookie, sent_csrf in (
                (None, csrf),
                (cookie, None),
                (cookie, other_csrf),
            ):
                with self.subTest(cookie=sent_cookie, csrf=sent_csrf):
                    self.assert_client_error(self.post(
                        "act/stop", {"pid": 123}, cookie=sent_cookie, csrf=sent_csrf
                    ))
            stop.assert_not_called()
            status, result, _ = self.post(
                "act/stop", {"pid": 123}, cookie=cookie, csrf=csrf
            )
            self.assertEqual(status, 200, result)
            stop.assert_called_once_with(123)
            with mock.patch.object(
                control.time, "time", return_value=time.time() + 8 * 3600 + 1
            ):
                self.assert_client_error(self.post(
                    "act/stop", {"pid": 123}, cookie=cookie, csrf=csrf
                ))
            stop.assert_called_once()

        log = self.home / "monitor-audit.log"
        records = [json.loads(line) for line in log.read_text().splitlines()]
        self.assertTrue(any(
            row["action"] == "stop" and row["outcome"] == "ok"
            for row in records
        ))
        self.assertEqual(log.stat().st_mode & 0o777, 0o600)

    def test_signout_requires_csrf_and_revokes_the_session(self):
        cookie, csrf = self.signin()
        with mock.patch.object(self.ctl, "state", return_value={}):
            self.assert_client_error(self.post("signout", cookie=cookie))
            self.assert_client_error(self.post("signout", cookie=cookie, csrf="wrong"))
            self.assertEqual(self.post("state", cookie=cookie, csrf=csrf)[0], 200)
            self.assertEqual(self.post("signout", cookie=cookie, csrf=csrf)[0], 200)
            self.assert_client_error(self.post("state", cookie=cookie, csrf=csrf))

    def test_invalid_post_bodies_and_lengths_return_400(self):
        for body in (b"[]", b"null", b'"text"', b"{"):
            with self.subTest(body=body):
                self.assertEqual(self.post("signin", body)[0], 400)
        self.assertEqual(self.post(
            "signin", b"", headers={"Content-Length": "invalid"}
        )[0], 400)

    def test_replay_marks_only_the_reviewed_evidence_as_accepted(self):
        ev = {"changed": ["out.json"], "revision": 1}
        gate = {"candidate": "a" * 40, "verdict": "changed", "evidence": json.dumps(ev)}
        self.store.runs.return_value = [{"id": "r"}]
        self.store.gates.return_value = {"adapter:replay": gate}
        events = []
        self.store.event.side_effect = (
            lambda run, kind, data, **kw: events.append((run, kind, {"data": data}))
        )
        self.store.events.side_effect = lambda run, kind: [
            event for event_run, event_kind, event in events
            if (event_run, event_kind) == (run, kind)
        ]
        sid, csrf = self.ctl.signin("review-code")
        params = {
            "run": "r", "stage": "replay", "candidate": gate["candidate"],
            "inputs": ev["changed"], "reason": "Expected output change",
            "evidence": stages._digest(ev),
        }
        for change in (
            {"candidate": "b" * 40},
            {"inputs": ["another.json"]},
            {"evidence": "stale"},
            {"reason": " "},
            {"reason": None},
        ):
            with self.subTest(change=change):
                with self.assertRaises(control.ControlError):
                    self.ctl.act(sid, csrf, "replay_accept", {**params, **change})
        self.store.event.assert_not_called()
        with (
            mock.patch("shiv.knowledge.check", return_value={
                "built": True, "changed": [], "removed": [], "stale_markers": [],
                "missing_required": [],
            }),
            mock.patch("shiv.engines.config", return_value=({}, {})),
            mock.patch.object(procs, "live", return_value=[]),
            mock.patch.object(control, "walls_status", return_value={}),
        ):
            self.assertEqual(len(self.ctl.state()["decisions"]), 1)
            self.ctl.act(sid, csrf, "replay_accept", params)
            self.assertEqual(self.store.event.call_args.kwargs["actor"], control.ACTOR)
            self.assertEqual(self.ctl.state()["decisions"], [])
            gate["evidence"] = json.dumps({**ev, "revision": 2})
            self.assertEqual(len(self.ctl.state()["decisions"]), 1)


class RunnerTests(unittest.TestCase):
    def test_non_active_runs_cannot_launch(self):
        store = mock.Mock()
        with mock.patch.object(
            flow, "budget_status", return_value={"over": [], "observed": {}}
        ) as budget:
            for state in ("paused", "closed", "cancelled"):
                with self.subTest(state=state):
                    store.run.return_value = {"state": state}
                    with self.assertRaises(flow.FlowError):
                        flow.check_can_launch(store, "r")
            budget.assert_not_called()
            store.run.return_value = {"state": "active"}
            flow.check_can_launch(store, "r")
            budget.assert_called_once_with(store, "r")

    @outside_sandbox("ps", ps_runs)
    @unittest.skipUnless(hasattr(os, "killpg"), "requires Unix process groups")
    def test_stop_terminates_the_group_after_the_leader_exits(self):
        descendant = (
            "import os, signal\n"
            "signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
            "os.write(1, b'ready\\n')\n"
            "while True:\n"
            "    signal.pause()\n"
        )
        launch = (
            "import subprocess, sys\n"
            "subprocess.call([sys.executable, '-c', sys.argv[1]])\n"
        )
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(
            procs, "_registry", return_value=Path(tmp)
        ):
            with subprocess.Popen(
                [sys.executable, "-c", launch, descendant],
                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                start_new_session=True,
            ) as leader:
                try:
                    self.assertTrue(select.select([leader.stdout], [], [], 5)[0])
                    self.assertEqual(leader.stdout.readline(), b"ready\n")
                    started = procs._started(leader.pid)
                    self.assertIsNotNone(started)
                    (Path(tmp) / f"{leader.pid}.json").write_text(json.dumps({
                        "pid": leader.pid, "started": started, "run": "r",
                    }))
                    # Reap the leader promptly so its zombie cannot mask the bug.
                    reaper = threading.Thread(target=leader.wait, daemon=True)
                    reaper.start()
                    result = procs.stop(leader.pid)
                    self.assertTrue(result["stopped"], result)
                    self.assertTrue(
                        select.select([leader.stdout], [], [], 3)[0],
                        "The descendant still holds the group's output pipe open",
                    )
                    self.assertEqual(leader.stdout.read(1), b"")
                finally:
                    try:
                        os.killpg(leader.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                    leader.wait(timeout=5)

    def test_shell_gate_requires_approval_for_engine_trials(self):
        from scripts import bash_gate

        self.assertTrue(bash_gate.rule(
            "python3", ["-m", "shiv.evals", "trial-run"], 0
        ))


if __name__ == "__main__":
    unittest.main()
