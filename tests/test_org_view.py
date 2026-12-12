"""Org chart data (shiv/monitor/org.py) and the monitor routes that serve it."""
import json
import os
import sqlite3
import tempfile
import threading
import time
import unittest
import urllib.error
from unittest import mock
import urllib.request
from http.server import ThreadingHTTPServer
from datetime import datetime
from pathlib import Path

from shiv.monitor import org, server
from shiv.runner.store import OWNER_ACTOR, Store
from shiv.telemetry.collect import collect
from tests import loopback, outside_sandbox

AGENT_COLS = "id, session, kind, description, model, started, ended, finished, transcript, tool_calls, " \
             "input_tokens, output_tokens, cache_creation_tokens, file_mtime, collected_at"


class OrgBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.db = str(self.dir / "shiv.db")
        self.s = Store(self.db)
        self.s.con.execute("CREATE TABLE IF NOT EXISTS agents (id TEXT PRIMARY KEY, project TEXT, session TEXT, "
                           "parent TEXT, link TEXT, kind TEXT, role TEXT, description TEXT, depth INTEGER, model TEXT, "
                           "started TEXT, ended TEXT, duration_s REAL, input_tokens INTEGER, output_tokens INTEGER, "
                           "cache_read_tokens INTEGER, cache_creation_tokens INTEGER, thinking_tokens INTEGER, "
                           "responses INTEGER, tool_calls TEXT, files_read TEXT, files_written TEXT, finished INTEGER, "
                           "tool_use_id TEXT, spawned TEXT, transcript TEXT, file_size INTEGER, file_mtime REAL, "
                           "meta_mtime REAL, collected_at TEXT)")
        self.run = self.s.new_run("demo", "/tmp/ws", 1000000, 36000)
        self.ceo = self.s.add_task(self.run, "orchestrator", "plan", depth=0, budget_tokens=900000,
                                   budget_seconds=30000, state="admitted")

    def tearDown(self):
        self.s.con.close()
        self.tmp.cleanup()

    def task(self, role, title, parent=None, depth=1, state="admitted"):
        return self.s.add_task(self.run, role, title, parent=parent or self.ceo, requested_by=parent or self.ceo,
                               depth=depth, budget_tokens=1000, budget_seconds=60, state=state)

    def transcript(self, name, records, age=0):
        path = self.dir / name
        path.write_text("\n".join(json.dumps(r) for r in records) + "\n")
        t = time.time() - age
        os.utime(path, (t, t))
        return str(path)

    def claude(self, task, agent, transcript, finished=0, session="s1"):
        with self.s.con:
            self.s.con.execute("INSERT INTO agents (%s) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)" % AGENT_COLS,
                               (session + "/" + agent, session, "subagent", "Repo overview and explanation",
                                "claude-opus-5-5", "2026-12-11T17:00:00+00:00", None, finished, transcript,
                                json.dumps({"Read": 2, "Bash": 1}), 10, 20, 5, None, "now"))
        if task:
            self.s.set_task_state(task, "launched", actor="orchestrator", data={"agent_id": agent, "session": session})

    def view(self, scope="all", now=None):
        return org.org_view(self.db, now=now, scope=scope)

    def agent(self, v, task_id):
        return next(a for a in v["agents"] if a["id"] == task_id)


TOOL_USE = {"type": "assistant", "timestamp": "2026-12-11T17:00:02Z",
            "message": {"content": [{"type": "tool_use", "id": "t2", "name": "Bash",
                                     "input": {"command": "cat /secret", "description": "PRIVATE words"}}]}}
TOOL_RESULT = {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": "t2",
                                                         "content": "SECRET output"}]}}


class StatusRules(OrgBase):
    def test_working_needs_a_recent_transcript_write_and_quiet_follows(self):
        t = self.task("coder", "build")
        self.claude(t, "a1", self.transcript("a1.jsonl", [TOOL_USE], age=10))
        v = self.view()
        a = self.agent(v, t)
        self.assertEqual(a["status"], "working")
        self.assertEqual(a["executors"][0]["live"], {"tool": "Bash", "at": "2026-12-11T17:00:02Z", "open": True})
        self.assertIsNotNone(v["next_change"])
        later = self.view(now=time.time() + org.WORKING_S + 5)
        self.assertEqual(self.agent(later, t)["status"], "quiet")

    def test_finished_transcript_is_done_and_final_task_state_wins(self):
        t = self.task("coder", "build")
        self.claude(t, "a1", self.transcript("a1.jsonl", [TOOL_USE, TOOL_RESULT]), finished=1)
        self.assertEqual(self.agent(self.view(), t)["executors"][0]["status"], "done")
        t2 = self.task("tester", "suite")
        self.s.event(self.run, "codex_launched", {"n": 1, "timeout": 900.0}, task_id=t2, actor="tester")
        self.s.set_task_state(t2, "failed", actor="runner")
        self.assertEqual(self.agent(self.view(), t2)["status"], "failed")

    def test_codex_running_then_overdue_then_done(self):
        t = self.task("tester", "suite")
        self.s.set_task_state(t, "launched", actor="runner", data={"tool": "codex"})
        self.s.event(self.run, "codex_launched", {"n": 1, "timeout": 100.0}, task_id=t, actor="tester")
        self.assertEqual(self.agent(self.view(), t)["status"], "running")
        late = self.view(now=time.time() + 100 + org.CODEX_GRACE_S + 5)
        self.assertEqual(self.agent(late, t)["status"], "overdue")
        self.s.event(self.run, "codex_finished", {"ok": True, "seconds": 40, "tokens": 900}, task_id=t, actor="tester")
        ex = self.agent(self.view(), t)["executors"][0]
        self.assertEqual((ex["status"], ex["tokens"]), ("done", 900))

    def test_a_retry_gets_its_own_result(self):
        t = self.task("tester", "suite")
        self.s.event(self.run, "codex_launched", {"n": 1, "timeout": 100.0}, task_id=t, actor="tester")
        second = self.s.event(self.run, "codex_launched", {"n": 2, "timeout": 100.0}, task_id=t, actor="tester")
        self.s.event(self.run, "codex_finished", {"ok": True, "launch": second}, task_id=t, actor="tester")
        ex = self.agent(self.view(now=time.time() + 500), t)["executors"]
        self.assertEqual([e["status"] for e in ex], ["overdue", "done"])
        old = self.task("tester", "older records without a launch id")
        self.s.event(self.run, "codex_launched", {"timeout": 100.0}, task_id=old, actor="tester")
        self.s.event(self.run, "codex_finished", {"ok": True}, task_id=old, actor="tester")
        self.assertEqual([e["status"] for e in self.agent(self.view(), old)["executors"]], ["done"])
        both = self.task("tester", "two open, one result, no launch id")
        self.s.event(self.run, "codex_launched", {"timeout": 100.0}, task_id=both, actor="tester")
        self.s.event(self.run, "codex_launched", {"timeout": 100.0}, task_id=both, actor="tester")
        self.s.event(self.run, "codex_finished", {"ok": True}, task_id=both, actor="tester")
        self.s.set_task_state(both, "launched", actor="runner", data={"tool": "codex"})
        a = self.agent(self.view(), both)
        self.assertEqual([e["status"] for e in a["executors"]], ["unconfirmed", "unconfirmed"])
        self.assertEqual(a["status"], "unconfirmed")
        st = self.task("evaluator", "stage twice")
        for _ in range(2):
            self.s.event(self.run, "stage_launched", {"stage": "offline"}, task_id=st, actor="runner")
        self.s.event(self.run, "gate", {"stage": "adapter:offline", "verdict": "pass"}, task_id=st, actor="runner")
        self.assertEqual([e["status"] for e in self.agent(self.view(), st)["executors"]],
                         ["unconfirmed", "unconfirmed"])

    def test_a_live_stage_closes_with_its_draft(self):
        t = self.task("evaluator", "live")
        launch = self.s.event(self.run, "stage_launched", {"stage": "live-draft"}, task_id=t, actor="runner")
        self.s.event(self.run, "live_draft", {"path": "/x", "stage": "live-draft", "launch": launch},
                     task_id=t, actor="runner")
        old = self.task("evaluator", "older live record")
        self.s.event(self.run, "stage_launched", {"stage": "live-draft"}, task_id=old, actor="runner")
        self.s.event(self.run, "live_draft", {"path": "/y"}, task_id=old, actor="runner")
        v = self.view(now=time.time() + org.STAGE_QUIET_S + 5)
        for task_id in (t, old):
            ex = self.agent(v, task_id)["executors"][0]
            self.assertEqual((ex["status"], ex["reason"]), ("done", "live-run draft written; the owner runs it"))

    def test_capture_gate_closes_its_replay_stage(self):
        t = self.task("evaluator", "replay")
        self.s.event(self.run, "stage_launched", {"stage": "replay"}, task_id=t, actor="runner")
        self.s.event(self.run, "gate", {"stage": "adapter:replay:capture", "verdict": "pass"}, task_id=t, actor="runner")
        self.assertEqual(self.agent(self.view(), t)["executors"][0]["status"], "done")

    def test_deadline_boundary_and_precision(self):
        t = self.task("coder", "build")
        path = self.transcript("a1.jsonl", [TOOL_USE], age=0)
        self.claude(t, "a1", path)
        seen = os.stat(path).st_mtime
        v = self.view(now=seen + 1)
        self.assertRegex(v["next_change"], r"\.\d{3}")
        self.assertEqual(self.agent(self.view(now=seen + org.WORKING_S), t)["status"], "quiet")
        d = next(x for x in v["directors"] if x["function"] == "engineering")
        self.assertEqual(d["last_activity"], self.agent(v, t)["status_at"])  # the evidence behind "working"
        at = datetime.fromisoformat(v["next_change"]).timestamp()
        states = lambda x: (x["ceo"]["status"], [a["status"] for a in x["agents"]])  # noqa: E731
        self.assertNotEqual(states(self.view(now=at)), states(v))  # by next_change, a status has changed

    def test_runner_stage_running_until_its_gate(self):
        t = self.task("evaluator", "score")
        self.s.event(self.run, "stage_launched", {"stage": "offline"}, task_id=t, actor="runner")
        self.assertEqual(self.agent(self.view(), t)["executors"][0]["status"], "running")
        self.assertEqual(self.agent(self.view(now=time.time() + org.STAGE_QUIET_S + 5), t)["executors"][0]["status"],
                         "quiet")
        self.s.event(self.run, "gate", {"stage": "adapter:offline", "verdict": "pass"}, task_id=t, actor="runner")
        self.assertEqual(self.agent(self.view(), t)["executors"][0]["status"], "done")

    def test_waiting_and_no_record(self):
        w = self.task("architect", "design")
        self.assertEqual(self.agent(self.view(), w)["status"], "waiting")
        n = self.task("validator", "check")
        self.s.set_task_state(n, "launched", actor="orchestrator", data={})
        a = self.agent(self.view(), n)
        self.assertEqual(a["status"], "no record")
        self.assertIn("without a recorded agent id", a["reason"])

    def test_directors_are_fixed_and_team_status_rolls_up(self):
        coder = self.task("coder", "build")
        self.claude(coder, "a1", self.transcript("a1.jsonl", [TOOL_USE]))
        eng = self.task("coder", "edge cases", parent=coder, depth=2)
        v = self.view()
        self.assertEqual([d["function"] for d in v["directors"]],
                         ["architecture", "engineering", "quality", "validation", "evaluation"])
        d = next(x for x in v["directors"] if x["function"] == "engineering")
        self.assertEqual((d["status"], d["team_status"], d["assignments"]), ("working", "team working", [coder]))
        e = self.agent(v, eng)
        self.assertEqual((e["rank"], e["director"], e["parent"]), ("manager", "director:engineering", coder))
        self.assertEqual(next(x for x in v["directors"] if x["function"] == "quality")["status"], "offline")
        self.assertEqual(v["ceo"]["team_status"], "team working")

    def test_scope_active_hides_closed_runs(self):
        self.task("coder", "build")
        self.assertEqual(len(self.view(scope="active")["agents"]), 1)
        self.s.con.execute("UPDATE runs SET state='done' WHERE id=?", (self.run,))
        self.assertEqual(self.view(scope="active")["agents"], [])
        self.assertEqual(len(self.view(scope=self.run)["agents"]), 1)


class SignOffs(OrgBase):
    def test_gates_are_attributed_only_through_the_build_gate(self):
        coder = self.task("coder", "build")
        other = self.task("coder", "second build")
        tester = self.task("tester", "suite")
        self.s.put_gate(self.run, "build", "info", coder, "coder", "abc", "manual", {})
        self.s.put_gate(self.run, "test", "pass", tester, "tester", "abc", "runner", {})
        self.s.put_gate(self.run, "validate", "pass", "task-x", "validator", "zzz", "manual", {})
        self.s.event(self.run, "integrated", {"candidate": "abc", "merge": "m1"}, task_id=self.ceo, actor="orchestrator")
        v = self.view()
        got = [(g["stage"], g["by_role"]) for g in self.agent(v, coder)["signoffs"]]
        self.assertEqual(got, [("test", "tester"), ("integrate", "orchestrator")])
        self.assertEqual(self.agent(v, other)["signoffs"], [])
        self.assertEqual(self.agent(v, tester)["signoffs"], [])  # judging is not the work being integrated
        self.assertEqual([g["stage"] for g in self.agent(v, tester)["judged"]], ["test"])
        self.assertEqual([u["stage"] for u in v["unattributed"]], ["validate"])
        self.s.event(self.run, "integrated", {"candidate": "other"}, task_id=self.ceo, actor="orchestrator")
        self.assertEqual([(u["stage"], u["candidate"]) for u in self.view()["unattributed"]],
                         [("integrate", "other"), ("validate", "zzz")])

    def test_owner_actions_listed_for_the_ceo(self):
        self.s.event(self.run, "run_paused", {}, actor=OWNER_ACTOR)
        self.assertEqual([o["kind"] for o in self.view()["ceo"]["owner_actions"]], ["run_paused"])


class OnlyShiv(OrgBase):
    def test_unlinked_sessions_titles_and_tool_inputs_never_appear(self):
        t = self.task("coder", "build")
        path = self.transcript("a1.jsonl", [TOOL_USE, TOOL_RESULT, TOOL_USE])
        self.claude(t, "a1", path)
        self.claude(None, "other", path, session="other-session")  # another session's agent, never linked
        text = json.dumps(self.view())
        for word in ("other-session", "Repo overview", "PRIVATE", "SECRET", "/secret"):
            self.assertNotIn(word, text)

    def test_last_tool_survives_bad_and_huge_lines_and_cleans_names(self):
        big = "x" * (org.TAIL_BYTES + 100)
        path = self.dir / "t.jsonl"
        path.write_text(json.dumps({"pad": big}) + "\nnot json\n" + json.dumps(
            {"message": {"content": [{"type": "tool_use", "id": "q", "name": "rm -rf <b>"}]}}) + "\n")
        self.assertEqual(org.last_tool(str(path)), {"tool": "tool", "at": None, "open": True})
        self.assertIsNone(org.last_tool(str(self.dir / "missing.jsonl")))
        path.write_text(json.dumps({"message": {"content": "plain text"}}) + "\n")
        self.assertIsNone(org.last_tool(str(path)))


class Revision(OrgBase):
    def test_revision_moves_with_records_and_open_transcripts(self):
        t = self.task("coder", "build")
        path = self.transcript("a1.jsonl", [TOOL_USE], age=50)
        self.claude(t, "a1", path)
        r1 = org.revision(self.db, max_age=0)
        self.assertEqual(r1, org.revision(self.db, max_age=0))
        os.utime(path, None)
        r2 = org.revision(self.db, max_age=0)
        self.assertNotEqual(r1, r2)
        self.s.put_gate(self.run, "plan", "pass", self.ceo, "orchestrator", None, "manual", {})
        self.assertNotEqual(r2, org.revision(self.db, max_age=0))



SID = "1a2b3c4d-0000-4000-8000-000000000001"
PLANTED = [{"type": "summary", "summary": "TITLE-SECRET"},
           {"type": "user", "timestamp": "2026-12-11T17:00:01Z", "message": {"content": "TEXT-SECRET in a prompt"}},
           {"type": "assistant", "timestamp": "2026-12-11T17:00:02Z",
            "message": {"id": "m1", "model": "claude-opus-5-5", "usage": {"output_tokens": 7},
                        "content": [{"type": "text", "text": "TEXT-SECRET in a reply"},
                                    {"type": "tool_use", "id": "t9", "name": "Bash",
                                     "input": {"command": "echo INPUT-SECRET"}}]}}]


class ShivSessions(OrgBase):
    """Shiv sessions: main transcripts in the projects folder named after the (injected) checkout."""
    def setUp(self):
        super().setUp()
        self.checkout = self.dir / "work" / "Open.Shiv"
        patch = mock.patch.object(org, "CHECKOUT", self.checkout)
        patch.start()
        self.addCleanup(patch.stop)
        self.projects = self.dir / "projects"
        self.home = self.projects / org.project_folder(self.checkout)

    def write(self, path, records, age):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("\n".join(json.dumps(r) for r in records) + "\n")
        t = time.time() - age
        os.utime(path, (t, t))
        return path

    def main(self, age, folder=None, sid=SID):
        return self.write((folder or self.home) / (sid + ".jsonl"), PLANTED, age)

    def sub(self, aid, age, finished, folder=None, under="", kind="shiv-coder"):
        path = self.write((folder or self.home) / SID / "subagents" / under / ("agent-%s.jsonl" % aid), PLANTED, age)
        path.with_name("agent-%s.meta.json" % aid).write_text(json.dumps(
            {"agentType": kind, "description": "check the suite", "finished": finished}))

    def collected(self, now=None, scope="all"):
        collect(str(self.projects), self.db)
        return self.view(scope, now)

    def test_project_folder_matches_claude_code(self):
        self.assertEqual(org.project_folder("/Users/a.b/SHIV"), "-Users-a-b-SHIV")

    def test_ceo_works_from_a_recent_session_then_quiet_then_offline(self):
        self.s.set_task_state(self.ceo, "done", actor="runner")  # no assignment keeps the CEO busy
        self.main(age=30)
        v = self.collected()
        self.assertEqual(v["ceo"]["status"], "working")
        self.assertRegex(v["ceo"]["reason"], r"^Shiv session 1a2b3c4d active \d+s ago; last tool Bash$")
        s = v["ceo"]["sessions"][0]
        self.assertEqual((s["id"], s["kind"], s["live"]["tool"], s["live"]["open"], s["tool_calls"], s["model"],
                          s["output_tokens"]), ("1a2b3c4d", "Shiv session", "Bash", True, 1, "claude-opus-5-5", 7))
        later = self.view(now=time.time() + org.WORKING_S)
        self.assertEqual((later["ceo"]["status"], later["ceo"]["sessions"][0]["status"]), ("quiet", "quiet"))
        gone = self.view(now=time.time() + org.SESSION_WINDOW_S)
        self.assertEqual((gone["ceo"]["status"], gone["ceo"]["sessions"]), ("offline", []))

    def test_other_project_folders_never_appear(self):
        other = self.projects / org.project_folder(self.dir / "elsewhere")
        self.main(age=5, folder=other)
        self.sub("x1", age=5, finished=False, folder=other)
        v = self.collected()
        self.assertEqual((v["ceo"]["sessions"], v["outside_org"]), ([], []))
        self.assertNotEqual(v["ceo"]["status"], "working")

    def test_unlinked_subagents_are_outside_the_org_and_linked_ones_only_under_their_task(self):
        self.main(age=5)
        self.sub("live", age=5, finished=False)
        self.sub("old-open", age=org.SESSION_WINDOW_S + 60, finished=False)
        self.sub("old-done", age=org.SESSION_WINDOW_S + 60, finished=True)
        self.sub("lnk", age=5, finished=False)
        t = self.task("coder", "build")
        collect(str(self.projects), self.db)
        self.s.set_task_state(t, "launched", actor="orchestrator", data={"agent_id": "lnk", "session": SID})
        v = self.view()
        got = {a["id"]: a for a in v["outside_org"]}
        self.assertEqual(set(got), {SID + "/live", SID + "/old-open"})
        a = got[SID + "/live"]
        self.assertEqual((a["kind"], a["session"], a["role"], a["description"], a["status"], a["should_report_to"]),
                         ("Launched outside the org", "1a2b3c4d", "shiv-coder", "check the suite", "working",
                          "Director of Engineering"))
        old = got[SID + "/old-open"]
        self.assertEqual(old["status"], "quiet")
        self.assertRegex(old["reason"], r"^finish not recorded; no transcript write for ")
        self.assertEqual([e["id"] for e in self.agent(v, t)["executors"]], [SID + "/lnk"])
        self.assertNotIn(SID + "/lnk", json.dumps([v["outside_org"], v["ceo"]]))

    def test_outside_org_agents_are_not_on_the_ceo_and_leave_its_team_status_alone(self):
        self.s.set_task_state(self.ceo, "done", actor="runner")
        self.main(age=5)
        before = self.collected()
        self.sub("stray", age=5, finished=False)
        v = self.collected()
        self.assertEqual([a["id"] for a in v["outside_org"]], [SID + "/stray"])
        self.assertFalse(v["ceo"].get("session_agents"))
        self.assertEqual((v["ceo"]["team_status"], v["ceo"]["counts"]),
                         (before["ceo"]["team_status"], before["ceo"]["counts"]))
        self.assertEqual(v["ceo"]["team_status"], "offline")

    def test_should_report_to_the_director_of_the_agent_type(self):
        self.main(age=5)
        self.sub("c", age=5, finished=False)
        self.sub("v", age=5, finished=False, kind="shiv-validator")
        self.sub("x", age=5, finished=False, kind="general-purpose")
        got = {a["id"]: a for a in self.collected()["outside_org"]}
        self.assertEqual(got[SID + "/c"]["should_report_to"], "Director of Engineering")
        self.assertEqual(got[SID + "/v"]["should_report_to"], "Director of Validation")
        self.assertEqual((got[SID + "/x"]["should_report_to"], got[SID + "/x"]["should_report_reason"]),
                         (None, "not an org role"))

    def test_a_deleted_transcript_is_not_listed(self):
        path = self.main(age=5)
        collect(str(self.projects), self.db)
        path.unlink()
        self.assertEqual(self.view()["ceo"]["sessions"], [])

    def test_workflow_agents_one_level_down_are_outside_the_org(self):
        self.main(age=5)
        self.sub("wf1", age=5, finished=False, under="workflows/wf_run-1")
        v = self.collected()
        self.assertEqual([a["id"] for a in v["outside_org"]], [SID + "/wf1"])

    def test_an_unlinked_agent_is_a_rule_break_only_after_the_link_grace(self):
        self.main(age=5)
        self.sub("new", age=5, finished=False)
        collect(str(self.projects), self.db)
        started = org._ts(PLANTED[1]["timestamp"])  # the transcript's first record
        fresh = self.view(now=started + 10)["outside_org"]
        late = self.view(now=started + org.LINK_GRACE_S + 1)["outside_org"]
        self.assertEqual([a["rule_broken"] for a in fresh], [False])
        self.assertEqual([a["rule_broken"] for a in late], [True])

    def test_a_launch_recorded_without_its_session_is_listed_once_as_pending(self):
        self.main(age=5)
        self.sub("nosess", age=5, finished=False)
        t = self.task("coder", "build")
        collect(str(self.projects), self.db)
        self.s.set_task_state(t, "launched", actor="orchestrator", data={"agent_id": "nosess"})
        v = self.view()
        self.assertEqual(v["outside_org"], [])
        self.assertEqual([e["id"] for e in self.agent(v, t)["executors"]], ["%s:nosess" % t])

    def test_revision_moves_when_a_live_session_transcript_is_written(self):
        path = self.main(age=60)
        collect(str(self.projects), self.db)
        r1 = org.revision(self.db, max_age=0)
        os.utime(path, None)
        self.assertNotEqual(r1, org.revision(self.db, max_age=0))

    def test_no_tool_input_message_text_or_title_leaks(self):
        self.main(age=5)
        self.sub("live", age=5, finished=False)
        text = json.dumps(self.collected())
        self.assertIn("Launched outside the org", text)
        for word in ("INPUT-SECRET", "TEXT-SECRET", "TITLE-SECRET", "echo"):
            self.assertNotIn(word, text)


@outside_sandbox("a localhost socket", loopback)
class Routes(OrgBase):
    def setUp(self):
        super().setUp()
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), server.make_handler(self.db, "TOK", 0))
        self.port = self.srv.server_address[1]
        self.srv.RequestHandlerClass = server.make_handler(self.db, "TOK", self.port)
        self.srv.daemon_threads = True
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.base = "http://127.0.0.1:%d" % self.port

    def tearDown(self):
        self.srv.shutdown()
        self.srv.server_close()
        super().tearDown()

    def get(self, path, headers=None):
        req = urllib.request.Request(self.base + path, headers=headers or {})
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
                return r.status, dict(r.headers), r.read()
        except urllib.error.HTTPError as e:
            return e.code, dict(e.headers), e.read()

    def test_org_needs_the_token(self):
        self.assertEqual(self.get("/api/org")[0], 403)
        code, _, body = self.get("/api/org?scope=all&t=TOK")
        self.assertEqual(code, 200)
        self.assertEqual(json.loads(body)["ceo"]["name"], "Shiv")

    def test_page_and_assets_under_a_strict_policy(self):
        code, headers, body = self.get("/?t=TOK")
        self.assertEqual(code, 200)
        csp = headers["Content-Security-Policy"]
        self.assertIn("script-src 'self';", csp)
        self.assertNotIn("script-src 'unsafe-inline'", csp)
        name = next(p.name for p in (server.STATIC / "assets").iterdir() if p.suffix == ".js")
        self.assertIn(("/assets/" + name).encode(), body)
        code, headers, _ = self.get("/assets/" + name)  # build files need no token
        self.assertEqual((code, headers["Content-Type"].split(";")[0]), (200, "text/javascript"))
        self.assertIn("immutable", headers["Cache-Control"])
        for bad in ("/assets/../server.py", "/assets/..%2Fserver.py", "/assets/.hidden.js", "/assets/x.py",
                    "/assets/missing.js"):
            self.assertEqual(self.get(bad)[0], 404, bad)
        self.assertEqual(self.get("/assets/" + name, {"Host": "evil.example:%d" % self.port})[0], 421)

    def test_stream_needs_the_token_sends_a_change_and_has_a_limit(self):
        self.assertEqual(self.get("/api/stream")[0], 403)
        old_seconds, server.STREAM_SECONDS = server.STREAM_SECONDS, 1
        try:
            code, headers, body = self.get("/api/stream?t=TOK")
            self.assertEqual((code, headers["Content-Type"]), (200, "text/event-stream"))
            self.assertIn(b"event: change\ndata: ", body)
        finally:
            server.STREAM_SECONDS = old_seconds
        self.assertLess(server.STREAMS._initial_value, 6)  # below a browser's connections per host
        old, server.STREAMS = server.STREAMS, threading.BoundedSemaphore(1)
        try:
            server.STREAMS.acquire()
            self.assertEqual(self.get("/api/stream?t=TOK")[0], 503)
        finally:
            server.STREAMS = old


if __name__ == "__main__":
    unittest.main()
