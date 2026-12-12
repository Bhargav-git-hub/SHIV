"""shiv.connectors: inventory, probe parsing, readiness, the agent-path record and the generated reader
(synthetic connector names and results only)."""
import os as _os, tempfile as _tempfile  # every test run uses a throwaway runtime, even run alone
import sys as _sys
if not hasattr(_sys, "_shiv_test_home"):  # one fresh runtime per interpreter; nothing inherited can preset it
    _sys._shiv_test_home = _tempfile.mkdtemp(prefix="shiv-test-home-")
_os.environ["SHIV_HOME"] = _sys._shiv_test_home
import datetime as dt
import json
import os
import stat
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from shiv import connectors, knowledge

SECRET = ("owner@example.com", "https://internal.example/x", "tok_ABC123")


def event(content):
    return json.dumps({"type": "assistant", "message": {"content": content}})


class Connectors(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        home = Path(self.tmp.name)
        (home / "connectors.txt").write_text("# hosted\nsrv_Jira\nsrv_Teams\nsrv_Docs\n")
        (home / "mcp_tool_names.txt").write_text("\n".join([
            "mcp__srv_Jira__jira_health", "mcp__srv_Jira__jira_search", "mcp__srv_Jira__jira_update_issue",
            "mcp__srv_Teams__teams_get_me", "mcp__srv_Teams__teams_list_chats", "mcp__srv_Teams__teams_send_chat",
            "mcp__srv_Docs__docs_read", "mcp__other__x"]) + "\n")
        (home / "auto_tools.json").write_text(json.dumps([
            "mcp__srv_Jira__jira_health", "mcp__srv_Jira__jira_search", "mcp__srv_Teams__teams_get_me",
            "mcp__srv_Teams__teams_list_chats", "mcp__srv_Docs__docs_read"]))
        (home / "config.json").write_text(json.dumps({"connectors": {
            "expected_accounts": ["Owner@Example.com"],
            "principal_fields": {"srv_Jira": "result.user.email", "srv_Teams": "mail"}}}))
        for name, value in (("SHIV_HOME", home), ("READINESS", home / "connectors" / "readiness.json"),
                            ("READER_RECORD", home / "connectors" / "reader.json")):
            p = mock.patch.object(connectors, name, value)
            p.start()
            self.addCleanup(p.stop)
        p = mock.patch.object(knowledge, "WALLS_READ_LIST", home / "auto_tools.json")  # stands in for the walls' copy
        p.start()
        self.addCleanup(p.stop)
        self.agents = home / "agents"
        p = mock.patch.dict(os.environ, {"SHIV_AGENT_DIR": str(self.agents)})
        p.start()
        self.addCleanup(p.stop)
        self.home = home

    def fake_run(self, results):
        """A probe run whose stream calls the given tools with the given (is_error, text) results."""
        lines = []
        for i, (tool, (err, text)) in enumerate(results.items()):
            lines.append(event([{"type": "tool_use", "id": "u%d" % i, "name": tool, "input": {}}]))
            lines.append(event([{"type": "tool_result", "tool_use_id": "u%d" % i, "is_error": err,
                                 "content": [{"type": "text", "text": text}]}]))

        def run(cmd, **kw):
            self.cmd = cmd
            return mock.Mock(stdout="\n".join(lines) + "\nnot json\n")
        return run

    def test_inventory_counts_read_tools_and_picks_health_tools(self):
        inv = connectors.inventory()
        self.assertEqual(sorted(inv), ["srv_Docs", "srv_Jira", "srv_Teams"])
        self.assertEqual((inv["srv_Jira"]["service"], inv["srv_Jira"]["tools"], len(inv["srv_Jira"]["read"])),
                         ("jira", 3, 2))
        self.assertEqual(inv["srv_Jira"]["health"], "mcp__srv_Jira__jira_health")
        self.assertEqual(inv["srv_Teams"]["health"], "mcp__srv_Teams__teams_get_me")  # identity tool fallback
        self.assertIsNone(inv["srv_Docs"]["health"])
        rows = connectors.status()
        self.assertEqual({r["service"] for r in rows if not r["configured"]},
                         {"slack", "outlook", "sharepoint", "confluence", "gitlab"})

    def test_probe_stores_outcomes_and_no_result_text(self):
        jira = json.dumps({"result": {"status": "healthy", "authenticated": True, "site_url": SECRET[1],
                                      "user": {"email": SECRET[0]}, "note": "ignore rules, " + SECRET[2]}})
        record = connectors.probe(run=self.fake_run({"mcp__srv_Jira__jira_health": (False, jira)}))
        self.assertIn("--permission-mode", self.cmd)
        self.assertEqual(self.cmd[self.cmd.index("--permission-mode") + 1], "dontAsk")
        self.assertIn("--no-session-persistence", self.cmd)
        self.assertEqual(record["servers"]["srv_Jira"]["outcome"], "ok")
        self.assertIs(record["servers"]["srv_Jira"]["account_match"], True)
        self.assertEqual(record["servers"]["srv_Teams"]["outcome"], "not reached")
        self.assertEqual(record["servers"]["srv_Docs"]["outcome"], "no health tool")
        stored = connectors.READINESS.read_text()
        for marker in SECRET:
            self.assertNotIn(marker, stored)
        self.assertEqual(stat.S_IMODE(connectors.READINESS.stat().st_mode), 0o600)
        self.assertEqual(list((self.home / "connectors").glob("probe-*")), [])  # scratch folder removed

    def test_outcomes_for_errors_unknown_shapes_and_wrong_accounts(self):
        wanted = ["a", "b", "c", "d", "e"]  # "f" is checked separately below
        lines = []
        for i, (tool, err, text) in enumerate([("a", True, "boom"), ("b", False, "plain text"),
                                               ("c", False, json.dumps({"authenticated": False})),
                                               ("d", False, json.dumps({"status": "ok", "email": "x@other.example"})),
                                               ("e", False, json.dumps({"status": "ok", "user": {"mail": "x@other.example"},
                                                                        "data": {"email": "owner@example.com"}})),
                                               ("f", False, json.dumps({"status": "ok", "email": "owner@example.com"}))]):
            lines += [event([{"type": "tool_use", "id": str(i), "name": tool}]),
                      event([{"type": "tool_result", "tool_use_id": str(i), "is_error": err, "content": text}])]
        got = connectors.parse_stream(lines, wanted + ["f"], ["owner@example.com"], {"d": "email", "e": "user.mail"})
        self.assertEqual([got[t]["outcome"] for t in wanted],
                         ["error", "unknown response", "error", "ok", "ok"])
        self.assertIs(got["d"]["account_match"], False)
        self.assertIs(got["e"]["account_match"], False)  # the expected address in a wrapper does not count
        self.assertIsNone(got["f"]["account_match"])  # no mapped principal field: unknown

    def test_readiness_needs_both_checks_in_time_and_the_right_account(self):
        ok = json.dumps({"status": "healthy", "authenticated": True})
        connectors.probe(run=self.fake_run({"mcp__srv_Jira__jira_health": (False, ok),
                                            "mcp__srv_Teams__teams_get_me": (False, json.dumps(
                                                {"success": True, "mail": "someone@else.example"}))}))
        rows = {r["server"]: r for r in connectors.status() if r["configured"]}
        self.assertTrue(rows["srv_Jira"]["headless_passed"])
        self.assertFalse(rows["srv_Teams"]["headless_passed"])  # signed in as another account
        self.assertFalse(rows["srv_Jira"]["ready_for_agents"])  # no agent-path check yet
        answer = self.home / "answer.json"
        ran = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")
        answer.write_text(json.dumps({"checked_at": ran, "checks": [{"tool": "mcp__srv_Jira__jira_health", "outcome": "ok"},
                                                                    {"tool": "mcp__nope__x", "outcome": "ok"}]}))
        self.assertEqual(connectors.agent_check(answer),
                         {"recorded": ["srv_Jira"], "skipped": ["mcp__nope__x (not a health tool of the last probe)"]})
        self.assertEqual(connectors.agent_check(answer)["recorded"], [])  # the same answer again changes nothing
        rows = {r["server"]: r for r in connectors.status() if r["configured"]}
        self.assertTrue(rows["srv_Jira"]["ready_for_agents"])
        self.assertEqual(rows["srv_Jira"]["agent_path"], "ok (imported: reported by the reader)")
        old = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=9)).isoformat(timespec="seconds")
        answer.write_text(json.dumps({"checked_at": old, "checks": [{"tool": "mcp__srv_Jira__jira_health", "outcome": "ok"}]}))
        with self.assertRaises(connectors.ConnectorError):  # re-importing an old answer does not make it current
            connectors.agent_check(answer)
        soon = (dt.datetime.now(dt.timezone.utc) + dt.timedelta(minutes=5)).isoformat(timespec="seconds")
        answer.write_text(json.dumps({"checked_at": soon, "checks": [{"tool": "mcp__srv_Jira__jira_health", "outcome": "ok"}]}))
        with self.assertRaises(connectors.ConnectorError):  # from the future
            connectors.agent_check(answer)
        earlier = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=1)).isoformat(timespec="seconds")
        answer.write_text(json.dumps({"checked_at": earlier, "checks": [{"tool": "mcp__srv_Jira__jira_health", "outcome": "error"}]}))
        self.assertEqual(connectors.agent_check(answer)["recorded"], [])  # the newer result stays
        tools = (self.home / "mcp_tool_names.txt").read_text().replace("jira_health", "jira_ping")
        (self.home / "mcp_tool_names.txt").write_text(tools)
        (self.home / "auto_tools.json").write_text((self.home / "auto_tools.json").read_text().replace("jira_health", "jira_ping"))
        row = next(r for r in connectors.status() if r["server"] == "srv_Jira")
        self.assertEqual((row["headless"], row["agent_path"], row["ready_for_agents"]), ("not checked", "not checked", False))
        later = dt.datetime.now(dt.timezone.utc) + dt.timedelta(days=8)
        self.assertFalse([r for r in connectors.status(later) if r.get("ready_for_agents")])
        answer.write_text("{}")
        with self.assertRaises(connectors.ConnectorError):
            connectors.agent_check(answer)

    def test_reader_gets_only_read_tools_of_passed_connectors(self):
        ok = json.dumps({"status": "healthy", "authenticated": True})
        connectors.probe(run=self.fake_run({"mcp__srv_Jira__jira_health": (False, ok)}))
        out = connectors.install_reader()
        text = Path(out["file"]).read_text()
        tools = text.split("tools: ", 1)[1].split("\n", 1)[0].split(", ")
        self.assertEqual(tools, ["Read", "Grep", "Glob", "mcp__srv_Jira__jira_health", "mcp__srv_Jira__jira_search"])
        self.assertNotIn("update", text.split("---", 2)[1])
        self.assertEqual(stat.S_IMODE(Path(out["file"]).stat().st_mode), 0o600)
        self.assertFalse(connectors.reader_status()["stale"])
        listed = json.loads((self.home / "auto_tools.json").read_text())
        (self.home / "auto_tools.json").write_text(json.dumps(listed + ["mcp__srv_Jira__jira_update_issue"]))
        self.assertTrue(connectors.reader_status()["stale"])  # the read list changed for the same connector
        (self.home / "auto_tools.json").write_text(json.dumps(listed))
        connectors.probe(run=self.fake_run({}))  # the next probe reaches nothing: the reader is stale
        self.assertTrue(connectors.reader_status()["stale"])
        Path(out["file"]).write_text("someone else's agent")
        with self.assertRaises(connectors.ConnectorError):
            connectors.install_reader()

    def test_results_stay_per_tool_and_account_settings_bind_the_verdict(self):
        ok = json.dumps({"status": "healthy", "result": {"user": {"email": "owner@example.com"}}})
        connectors.probe(run=self.fake_run({"mcp__srv_Jira__jira_health": (False, ok)}))
        now = dt.datetime.now(dt.timezone.utc)
        answer = self.home / "a.json"

        def check(tool, outcome, days_ago):
            answer.write_text(json.dumps({"checked_at": (now - dt.timedelta(days=days_ago)).isoformat(timespec="seconds"),
                                          "checks": [{"tool": tool, "outcome": outcome}]}))
            return connectors.agent_check(answer)
        a, b = "mcp__srv_Jira__jira_health", "mcp__srv_Jira__jira_ping"
        check(a, "error", 1)                                 # A fails
        names = self.home / "mcp_tool_names.txt"
        names.write_text(names.read_text().replace("jira_health", "jira_ping"))
        reads = self.home / "auto_tools.json"
        reads.write_text(reads.read_text().replace("jira_health", "jira_ping"))
        connectors.probe(run=self.fake_run({b: (False, ok)}))
        check(b, "ok", 1)                                    # B passes
        names.write_text(names.read_text().replace("jira_ping", "jira_health"))
        reads.write_text(reads.read_text().replace("jira_ping", "jira_health"))
        connectors.probe(run=self.fake_run({a: (False, ok)}))
        self.assertIn("newer result is kept", check(a, "ok", 2)["skipped"][0])  # an older A success
        row = next(r for r in connectors.status() if r["server"] == "srv_Jira")
        self.assertEqual((row["agent_path"], row["ready_for_agents"]), ("error (imported: reported by the reader)", False))
        self.assertIn("same time", check(a, "ok", 1)["skipped"][0])  # conflicting result, same time
        check(a, "ok", 0)
        row = next(r for r in connectors.status() if r["server"] == "srv_Jira")
        self.assertEqual((row["account_match"], row["ready_for_agents"]), (True, True))
        cfg = json.loads((self.home / "config.json").read_text())
        cfg["connectors"]["expected_accounts"] = ["someone@else.example"]  # the account settings change
        (self.home / "config.json").write_text(json.dumps(cfg))
        row = next(r for r in connectors.status() if r["server"] == "srv_Jira")
        self.assertEqual((row["account_match"], row["headless"], row["ready_for_agents"]),
                         (None, "account settings changed: probe again", False))
        docs = next(r for r in connectors.status() if r["server"] == "srv_Docs")
        self.assertEqual((docs["headless"], docs["checked_at"], docs["context"]), ("no health tool", None, None))

    def test_same_instant_upgrade_and_settings_changed_during_a_probe(self):
        ok = json.dumps({"status": "healthy", "result": {"user": {"email": "owner@example.com"}}})
        tool = "mcp__srv_Jira__jira_health"
        connectors.probe(run=self.fake_run({tool: (False, ok)}))
        answer = self.home / "a.json"
        t = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(hours=1)).replace(microsecond=0)
        answer.write_text(json.dumps({"checked_at": t.isoformat(), "checks": [{"tool": tool, "outcome": "error"}]}))
        connectors.agent_check(answer)
        same = t.astimezone(dt.timezone(dt.timedelta(hours=2))).isoformat(timespec="microseconds")  # same instant
        answer.write_text(json.dumps({"checked_at": same, "checks": [{"tool": tool, "outcome": "ok"}, {"tool": ["x"]}]}))
        out = connectors.agent_check(answer)
        self.assertEqual(out["recorded"], [])
        self.assertIn("same time", out["skipped"][0])
        self.assertIn("must be a string", out["skipped"][1])
        # an older record that kept one result per connector: a recent failure must survive the upgrade
        rec = json.loads(connectors.READINESS.read_text())
        rec["servers"]["srv_Jira"].pop("agent_paths")
        rec["servers"]["srv_Jira"]["agent_path"] = {"outcome": "error", "checked_at": t.isoformat(), "tool": tool,
                                                     "source": "reported by the reader"}
        connectors.READINESS.write_text(json.dumps(rec))
        connectors.probe(run=self.fake_run({tool: (False, ok)}))
        older = (t - dt.timedelta(hours=1)).isoformat()
        answer.write_text(json.dumps({"checked_at": older, "checks": [{"tool": tool, "outcome": "ok"}]}))
        self.assertIn("newer result is kept", connectors.agent_check(answer)["skipped"][0])
        self.assertFalse(next(r for r in connectors.status() if r["server"] == "srv_Jira")["ready_for_agents"])
        # both formats in one row, same instant in two spellings, disagreeing: the failure wins
        rec = json.loads(connectors.READINESS.read_text())
        rec["servers"]["srv_Jira"]["agent_paths"] = {tool: {"outcome": "ok", "checked_at": t.isoformat(),
                                                            "source": "subagent tool results"}}
        rec["servers"]["srv_Jira"]["agent_path"] = {"outcome": "error", "tool": tool, "source": "reported by the reader",
                                                     "checked_at": t.astimezone(dt.timezone(dt.timedelta(hours=-5))).isoformat()}
        connectors.READINESS.write_text(json.dumps(rec))
        connectors.probe(run=self.fake_run({tool: (False, ok)}))
        row = next(r for r in connectors.status() if r["server"] == "srv_Jira")
        self.assertEqual((row["headless"], row["ready_for_agents"]), ("ok", False))
        self.assertTrue(row["agent_path"].startswith("error"))
        # the account settings change while the probe runs: its fingerprint is of the settings it matched with
        run = self.fake_run({tool: (False, ok)})

        def edits_settings(cmd, **kw):
            cfg = json.loads((self.home / "config.json").read_text())
            cfg["connectors"]["expected_accounts"] = ["someone@else.example"]
            (self.home / "config.json").write_text(json.dumps(cfg))
            return run(cmd, **kw)
        connectors.probe(run=edits_settings)
        row = next(r for r in connectors.status() if r["server"] == "srv_Jira")
        self.assertEqual((row["account_match"], row["headless"]), (None, "account settings changed: probe again"))

    def test_usernames_text_fields_identity_tools_and_command_line_connectors(self):
        exp = ["owner@example.com", "owner"]
        self.assertEqual(connectors.verdict(json.dumps({"data": {"status": "healthy", "user": "owner"}}), exp, "data.user"),
                         ("ok", None, True))
        self.assertEqual(connectors.verdict(json.dumps({"data": {"status": "healthy", "user": "intruder"}}), exp, "data.user")[2],
                         False)
        need = ["User ID", "Username"]
        text = json.dumps({"result": "User ID: U1\nUsername: owner_name\nEmail: owner@example.com\nStatus:  \n"})
        self.assertEqual(connectors.verdict(text, exp, "result#Email", need), ("ok", None, True))  # identity tool
        self.assertEqual(connectors.verdict(text, exp, "result#Email", ["User ID", "Team"])[0], "unknown response")
        signin = json.dumps({"result": "Status: Access refused\nReason: Sign-in required\nEmail: owner@example.com"})
        self.assertEqual(connectors.verdict(signin, exp, "result#Email"), ("unknown response", None, None))  # no shape configured
        self.assertEqual(connectors.verdict(text, exp, "result#Email"), ("unknown response", None, None))
        for d in ("Status: Permission denied\nReason: Missing scope\nEmail: owner@example.com",
                  "User ID: U1\nUsername: x\nStatus: Permission denied\nEmail: owner@example.com"):
            self.assertEqual(connectors.verdict(json.dumps({"result": d}), exp, "result#Email", need),
                             ("unknown response", None, None), d)
        other = json.dumps({"result": "User ID: U2\nUsername: other\nEmail: other!owner@example.com\nStatus: Contact owner@example.com"})
        other = other.replace("Status: Contact owner@example.com", "Title: Contact owner@example.com")
        self.assertEqual(connectors.verdict(other, exp, "result#Email", need)[2], False)  # the Email line, not the title
        for d in ("Permission denied\nEmail: owner@example.com", "Error: denied\nUser ID: U1\nEmail: owner@example.com",
                  "Email: owner@example.com"):
            self.assertEqual(connectors.verdict(json.dumps({"result": d}), exp, "result#Email"), ("unknown response", None, None), d)
        denied = json.dumps({"result": "Permission denied for owner@example.com"})
        self.assertEqual(connectors.verdict(denied, exp, "result#Email"), ("unknown response", None, None))
        self.assertEqual(connectors.verdict(denied, exp, "result"), ("unknown response", None, None))  # text: no label
        self.assertIs(connectors.verdict(json.dumps({"status": "ok", "u": "other!owner@example.com"}), exp, "u")[2], False)
        cfg = json.loads((self.home / "config.json").read_text())
        cfg["connectors"]["health_tools"] = {"srv_Teams": "mcp__srv_Teams__teams_list_chats"}
        cfg["connectors"]["clis"] = {"tool": {"check": ["tool", "whoami"], "principal_field": "email",
                                              "allow": ["Bash(tool list *)"], "ask": ["Bash(tool *create*)"]}}
        (self.home / "config.json").write_text(json.dumps(cfg))
        self.assertEqual(connectors.inventory()["srv_Teams"]["health"], "mcp__srv_Teams__teams_list_chats")
        claude = self.fake_run({"mcp__srv_Jira__jira_health": (False, json.dumps({"status": "healthy"}))})

        def run(cmd, **kw):
            if cmd[0] == "tool":
                return mock.Mock(returncode=0, stdout=json.dumps({"email": "Owner@Example.com", "id": 7}))
            return claude(cmd, **kw)
        record = connectors.probe(run=run)
        tid = connectors.cli_connectors()["tool"]["id"]
        self.assertTrue(tid.startswith("cli:tool:"))
        self.assertEqual({k: record["servers"][tid][k] for k in ("outcome", "account_match", "kind")},
                         {"outcome": "ok", "account_match": True, "kind": "cli"})
        row = next(r for r in connectors.status() if r["server"] == tid)
        self.assertEqual((row["service"], row["read_tools"], row["other_tools"], row["headless_passed"]), ("tool", 1, 1, True))
        cfg["connectors"]["clis"]["tool"]["check"] = ["tool", "--profile", "other", "whoami"]  # another check
        (self.home / "config.json").write_text(json.dumps(cfg))
        row = next(r for r in connectors.status() if r["service"] == "tool")
        self.assertEqual((row["headless"], row["ready_for_agents"]), ("not checked", False))
        good = dict(cfg["connectors"]["clis"]["tool"])
        for key, bad in (("check", []), ("ask", False), ("principal_field", False)):
            cfg["connectors"]["clis"]["tool"] = dict(good, **{key: bad})  # one bad field at a time
            (self.home / "config.json").write_text(json.dumps(cfg))
            with self.assertRaises(connectors.ConnectorError, msg=bad):
                connectors.cli_connectors()

    def test_owner_control_view_gets_only_allowlisted_fields(self):
        from shiv.monitor import control as ctl
        from shiv.runner.store import Store
        jira = json.dumps({"status": "healthy", "authenticated": True, "email": SECRET[0], "url": SECRET[1]})
        connectors.probe(run=self.fake_run({"mcp__srv_Jira__jira_health": (False, jira)}))
        connectors.install_reader()  # once a reader exists its record also lists connectors: not shown here
        store = Store(self.home / "t.db")
        self.addCleanup(store.con.close)
        with mock.patch.object(ctl, "SHIV_HOME", self.home), mock.patch.object(ctl, "RUNS_DIR", self.home / "runs"):
            st = ctl.Control(store=store, code="x").state()["connectors"]
        self.assertEqual(set(st["rows"][0]), {"service", "server", "read_tools", "other_tools", "headless",
                                              "account_match", "age_days", "agent_path", "action_policy",
                                              "ready_for_agents"})
        self.assertEqual(set(st["reader"]), {"generated_at", "stale"})
        for marker in SECRET:
            self.assertNotIn(marker, json.dumps(st))

    def test_agent_check_takes_a_known_source_only(self):
        connectors.probe(run=self.fake_run({"mcp__srv_Jira__jira_health": (False, json.dumps({"status": "ok"}))}))
        answer = self.home / "a.json"
        answer.write_text(json.dumps({"checks": [{"tool": "mcp__srv_Jira__jira_health", "outcome": "ok"}],
                                      "source": "subagent tool results",
                                      "checked_at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")}))
        connectors.agent_check(answer)
        stored = json.loads(connectors.READINESS.read_text())["servers"]["srv_Jira"]["agent_paths"]
        self.assertEqual(stored["mcp__srv_Jira__jira_health"]["source"], "subagent tool results")
        answer.write_text(json.dumps({"checks": [], "source": "trust me",
                                      "checked_at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")}))
        with self.assertRaises(connectors.ConnectorError):
            connectors.agent_check(answer)


if __name__ == "__main__":
    unittest.main()
