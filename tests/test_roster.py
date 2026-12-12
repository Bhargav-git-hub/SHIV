"""The monitor shows OpenShiv's own agents only."""
import os as _os, tempfile as _tempfile  # every test run uses a throwaway runtime, even run alone
import sys as _sys
if not hasattr(_sys, "_shiv_test_home"):  # one fresh runtime per interpreter; nothing inherited can preset it
    _sys._shiv_test_home = _tempfile.mkdtemp(prefix="shiv-test-home-")
_os.environ["SHIV_HOME"] = _sys._shiv_test_home
import io
import json
import tempfile
import threading
import unittest
import urllib.request
from contextlib import redirect_stdout
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock

from shiv import mcp_server
from shiv.monitor import server
from shiv.monitor import roster as sa
from shiv.runner import __main__ as runner
from shiv.runner.store import Store
from shiv.telemetry import collect
from tests import loopback, outside_sandbox


class ShivOnly(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.db = str(self.home / "t.db")
        collect._open(self.db).close()  # the telemetry schema, as the collector creates it
        self.store = Store(self.db)
        self.addCleanup(self.store.con.close)
        self.run_id = self.store.new_run("r", tmp.name, 0, 0)
        p = mock.patch.object(sa, "SHIV_HOME", self.home)
        p.start()
        self.addCleanup(p.stop)

    def task(self):
        return self.store.add_task(self.run_id, "coder", "t", scope=["x"], budget_tokens=10, budget_seconds=10,
                                   state="admitted")

    def launch(self, task, agent_id=None, session="s1"):  # session=None: an older launch without one
        data = {"agent_id": agent_id} if agent_id else {}
        if agent_id and session:
            data["session"] = session
        self.store.set_task_state(task, "launched", actor="orchestrator", data=data)

    def row(self, aid, desc="", out=7):
        cols = [r[1] for r in self.store.con.execute("PRAGMA table_info(agents)")]
        row = {c: None for c in cols}
        row.update(id=aid, session=aid.split("/")[0], role="general-purpose", description=desc,
                   output_tokens=out, started="2026-12-10T00:00:00+00:00")
        self.store.con.execute("INSERT INTO agents (%s) VALUES (%s)" % (",".join(row), ",".join("?" * len(row))),
                               list(row.values()))

    def shown(self):
        return [(a["id"], a["task"]) for g in sa.shiv_agents(self.db)["groups"] for a in g["agents"]]

    def test_only_launch_id_links_and_a_copied_tag_never_counts(self):
        a, b = self.task(), self.task()
        self.launch(a, "aaa1")
        self.row("s1/aaa1", "shiv:%s coder" % a)
        self.row("s2/zzz9", "shiv:%s copied by someone else" % a)  # same tag, no launch record
        self.row("s2/yyy8", "shiv:%s" % b)                         # tag of a task with no launch at all
        self.row("s3/other", "some other session's agent")
        self.assertEqual(sa.shiv_agent_ids(self.db), {"s1/aaa1"})
        self.assertEqual(self.shown(), [("s1/aaa1", a)])

    def test_only_the_owner_can_name_the_session_of_an_older_launch(self):
        a = self.task()
        self.launch(a, "aaa1", session=None)
        self.row("s1/aaa1")
        self.store.event(self.run_id, "launch_session", {"agent_id": "aaa1", "session": "s1"}, task_id=a, actor="orchestrator")
        self.assertEqual(sa.shiv_agent_ids(self.db), set())  # an agent cannot attach a session
        self.store.event(self.run_id, "launch_session", {"agent_id": "aaa1", "session": "s1"}, task_id=a,
                         actor="owner (monitor)")
        self.assertEqual(sa.shiv_agent_ids(self.db), {"s1/aaa1"})

    def test_launch_id_wins_over_a_tag_naming_another_task(self):
        a, b = self.task(), self.task()
        self.launch(b, "bbb2")
        self.row("s1/bbb2", "shiv:%s (mentions task a)" % a)
        self.assertEqual(self.shown(), [("s1/bbb2", b)])
        self.assertEqual(self.store.task_usage(a)["output_tokens"], 0)
        self.assertEqual(self.store.task_usage(b)["output_tokens"], 7)

    def test_ambiguous_and_missing_records_are_listed_not_counted(self):
        c, d, e, f1, f2 = self.task(), self.task(), self.task(), self.task(), self.task()
        self.launch(c, "ccc3", session=None)  # older launch: bare id only, never matched by suffix
        self.row("s2/ccc3")                    # the only row with that id, from another session
        self.launch(d, "ddd4")                 # no transcript collected yet
        self.launch(e)                         # an old record with no agent id
        self.launch(f1, "fff5")
        self.launch(f2, "fff5")                # two tasks claim one launch
        self.row("s1/fff5")
        data = sa.shiv_agents(self.db)
        got = {}
        for g in data["groups"]:
            for a in g["agents"]:
                got.setdefault(a["task"], a)
        self.assertEqual({k: v["kind"] for k, v in got.items()},
                         {c: "Claude launch", d: "Claude launch", e: "Claude launch", f1: "Claude launch",
                          f2: "Claude launch"})
        self.assertIn("without its session", got[c]["description"])
        self.assertIn("several tasks", got[f1]["description"])
        self.assertIn("no transcript record yet", got[d]["description"])
        self.assertIn("without a recorded agent id", got[e]["description"])
        self.assertEqual(sa.shiv_agent_ids(self.db), set())
        self.assertIsNone(data["total"]["output_tokens"])  # nothing measured is unknown, not zero
        self.assertEqual(self.store.task_usage(c)["unlinked_launches"], 1)
        self.assertEqual(data["total"]["agents"], 0)

    def test_a_recorded_session_matches_exactly_and_never_another_sessions_record(self):
        a = self.task()
        self.launch(a, "aaa1", session="s1")
        self.row("s2/aaa1", "unrelated, same agent id, collected first")
        self.assertEqual(sa.shiv_agent_ids(self.db), set())
        self.row("s1/aaa1", "the real launch")
        self.assertEqual(sa.shiv_agent_ids(self.db), {"s1/aaa1"})

    def test_a_null_cache_read_count_makes_observed_usage_incomplete(self):
        a = self.task()
        self.launch(a, "aaa1")
        self.row("s1/aaa1")
        self.store.con.execute("UPDATE agents SET duration_s=1, input_tokens=1, cache_creation_tokens=0, "
                               "cache_read_tokens=NULL WHERE id='s1/aaa1'")
        from shiv.runner import flow
        self.assertEqual(flow.budget_status(self.store, self.run_id)["observed_complete"], False)
        self.store.con.execute("UPDATE agents SET cache_read_tokens=0 WHERE id='s1/aaa1'")
        self.assertEqual(flow.budget_status(self.store, self.run_id)["observed_complete"], True)

    def test_a_codex_run_without_its_finish_makes_observed_usage_incomplete(self):
        from shiv.runner import flow
        t = self.task()
        self.store.event(self.run_id, "codex_launched", {"n": 1}, task_id=t, actor="tester")
        self.assertEqual(flow.budget_status(self.store, self.run_id)["observed_complete"], False)
        self.store.event(self.run_id, "codex_finished", {"ok": True, "tokens": 5, "seconds": 1}, task_id=t, actor="tester")
        self.assertEqual(flow.budget_status(self.store, self.run_id)["observed_complete"], True)

    def test_status_says_not_finished_not_failed_and_counts_exclude_unlinked_launches(self):
        a, b = self.task(), self.task()
        self.launch(a, "aaa1")
        self.row("s1/aaa1")
        self.store.con.execute("UPDATE agents SET finished=0 WHERE id='s1/aaa1'")
        self.launch(b, "bbb2")  # no transcript yet
        data = sa.shiv_agents(self.db)
        got = {a["task"]: a["status"] for g in data["groups"] for a in g["agents"]}
        self.assertEqual(got, {a: "not finished", b: "no record"})
        self.assertEqual((data["total"]["agents"], data["total"]["unlinked_launches"]), (1, 1))
        from shiv.runner import flow
        status = flow.budget_status(self.store, self.run_id)
        self.assertEqual((status["observed_complete"], status["unlinked_launches"], status["unmeasured_agents"]),
                         (False, 1, 1))  # the linked row has no duration or input count

    def test_cost_keeps_precision_and_a_bad_check_line_is_skipped_with_a_note(self):
        (self.home / "evals").mkdir()
        (self.home / "evals" / "trials.json").write_text(json.dumps({
            "t1": {"case_id": "v-1", "made": "2026-12-10",
                   "engine_run": {"engine": "claude", "exit": 0, "cost_usd": 0.004, "usage": {"output_tokens": 3}}},
            "t2": {"engine_run": True}, "t3": {"engine_run": {"usage": [1]}},
            "t4": {"case_id": "v-2", "engine_run": {"engine": "codex", "exit": 0,
                                                    "usage": {"total_tokens": None, "input_tokens": 4, "output_tokens": 3}}},
            "t6": {"case_id": "v-4", "engine_run": {"engine": "codex", "exit": 0,
                                                    "usage": {"total_tokens": True, "input_tokens": 4, "output_tokens": 3}}},
            "t5": {"case_id": "v-3"}}))  # a subagent trial: no engine run, nothing to show
        (self.home / "engine-qualifications.jsonl").write_bytes(
            b'{"profile": "review", "passed": true}\nnot json\nnull\n\xff\xfe\n{}\n'
            b'{"profile": "x", "passed": "false"}\n{"profile": "edit", "passed": true}\n')
        data = sa.shiv_agents(self.db)
        self.assertEqual(data["total"]["cost_usd"], 0.004)
        checks = [g for g in data["groups"] if g["id"] == "checks"][0]["agents"]
        self.assertEqual([c["task"] for c in checks], ["review", "edit"])
        trials = {t["id"]: t for g in data["groups"] for t in g["agents"] if t["kind"] == "engine run"}
        self.assertEqual(sorted(trials), ["trial-t1", "trial-t4", "trial-t6"])
        self.assertEqual(trials["trial-t4"]["all_tokens"], 7)  # a null total falls back to the breakdown
        self.assertEqual(trials["trial-t6"]["all_tokens"], 7)  # so does a boolean one
        self.assertEqual(data["notes"], ["evals/trials.json: 2 malformed trial record(s) skipped",
                                         "engine-qualifications.jsonl: 5 unreadable or incomplete line(s) skipped"])

    @outside_sandbox("a localhost socket", loopback)
    def test_detail_paths_refuse_agents_shiv_did_not_launch(self):
        a = self.task()
        self.launch(a, "aaa1")
        self.row("s1/aaa1", "x")
        self.row("s2/other", "shiv:%s" % a)
        srv = ThreadingHTTPServer(("127.0.0.1", 0), server.make_handler(self.db, "TOK", 0))
        srv.RequestHandlerClass = server.make_handler(self.db, "TOK", srv.server_port)  # Host check needs the port
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)

        def get(aid):
            req = urllib.request.Request("http://127.0.0.1:%d/api/agents?id=%s" % (srv.server_port, aid),
                                         headers={"X-Shiv-Token": "TOK"})
            with urllib.request.urlopen(req) as r:
                return json.loads(r.read())
        self.assertEqual([r["id"] for r in get("s1/aaa1")], ["s1/aaa1"])
        self.assertEqual(get("s2/other"), [])
        with mock.patch.object(mcp_server, "DEFAULT_DB", self.db), mock.patch.object(mcp_server, "_refresh"):
            self.assertEqual(mcp_server._call("shiv_agent", {"id": "s1/aaa1"})["id"], "s1/aaa1")
            self.assertIn("error", mcp_server._call("shiv_agent", {"id": "s2/other"}))
            got = mcp_server._call("shiv_session_agents", {})  # resolved from Shiv's own sessions only
            self.assertEqual((got["session"], [x["id"] for x in got["agents"]]), ("s1", ["s1/aaa1"]))
            self.assertIn("error", mcp_server._call("shiv_session_agents", {"session": "s2"}))

    def test_runner_records_the_launching_session_and_refuses_without_one(self):
        a, b = self.task(), self.task()
        env = {k: v for k, v in _os.environ.items() if k != "CLAUDE_CODE_SESSION_ID"}
        with mock.patch.object(runner, "Store", return_value=self.store), redirect_stdout(io.StringIO()) as out:
            with mock.patch.dict(_os.environ, {"CLAUDE_CODE_SESSION_ID": "s9"}):
                self.assertEqual(runner.main(["task-state", "--task", a, "--state", "launched", "--agent-id", "x1"]), 0)
            with mock.patch.dict(_os.environ, env, clear=True):
                self.assertEqual(runner.main(["task-state", "--task", b, "--state", "launched", "--agent-id", "x2"]), 2)
        self.assertIn("launching session", out.getvalue())
        self.assertEqual(self.store.events(self.run_id, "task_launched")[-1]["data"], {"agent_id": "x1", "session": "s9"})
        self.assertEqual(self.store.task(b)["state"], "admitted")

    def test_runner_refuses_a_launch_without_its_agent_id(self):
        a = self.task()
        with mock.patch.object(runner, "Store", return_value=self.store), redirect_stdout(io.StringIO()) as out:
            self.assertEqual(runner.main(["task-state", "--task", a, "--state", "launched"]), 2)
        self.assertIn("--agent-id", out.getvalue())
        self.assertEqual(self.store.task(a)["state"], "admitted")


if __name__ == "__main__":
    unittest.main()
