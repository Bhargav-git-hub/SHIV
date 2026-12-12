"""Engines: data policy, command engine, reply parsing (stub commands only; no model calls)."""
import os as _os, tempfile as _tempfile  # every test run uses a throwaway runtime, even run alone
import sys as _sys
if not hasattr(_sys, "_shiv_test_home"):  # one fresh runtime per interpreter; nothing inherited can preset it
    _sys._shiv_test_home = _tempfile.mkdtemp(prefix="shiv-test-home-")
_os.environ["SHIV_HOME"] = _sys._shiv_test_home
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from shiv import engines
from tests import isolation_incidental


@unittest.skipUnless(sys.platform == "darwin", "the isolation backend under test is macOS")
@isolation_incidental
class Engines(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.defn = root / "shiv-x.md"
        self.defn.write_text("---\nname: shiv-x\n---\nDefinition version: shiv-x/1\nBe brief.\n")
        stub = root / "stub.py"
        stub.write_text("import sys\ntext = sys.stdin.read()\nprint('got %d chars' % len(text))\n"
                        "print('{\"verdict\": \"pass\", \"definition\": \"shiv-x/1\"}')\n")
        cfg = {"local": {"kind": "command", "data": "company", "local": True, "argv": [sys.executable, "-I", str(stub)],
                         "readable": [str(root)]},
               "remote": {"kind": "command", "data": "public", "argv": [sys.executable, "-I", str(stub)]}}
        p = mock.patch.object(engines, "config", lambda: (dict(engines.DEFAULT_ENGINES, **cfg), {}))
        p.start()
        self.addCleanup(p.stop)
        self.root = root

    @isolation_incidental
    def test_local_command_engine_runs_isolated_and_returns_text(self):
        with mock.patch.object(engines, "isolate", wraps=engines.isolate) as isolate:
            res = engines.run("validator", self.defn, "PACKET", self.root, engine="local", needs_tools=False)
        self.assertEqual(isolate.call_count, 1)  # the command went through the isolation backend
        self.assertTrue(res["ok"], res)
        self.assertEqual(engines.json_answer(res["text"]), {"verdict": "pass", "definition": "shiv-x/1"})
        self.assertIsNone(res["usage"])  # unknown, not zero

    def test_company_data_never_goes_to_an_uncleared_engine(self):
        with self.assertRaisesRegex(engines.EngineError, "not cleared"):
            engines.run("validator", self.defn, "PACKET", self.root, engine="remote")

    @isolation_incidental
    def test_public_work_may_use_it(self):
        self.assertTrue(engines.run("validator", self.defn, "x", self.root, engine="remote", company=False, needs_tools=False)["ok"])

    def test_review_profile_has_no_shell_only_the_isolated_run_tool(self):
        tools = engines.allowed_tools("review")
        self.assertFalse([t for t in tools if t.startswith("Bash")], tools)
        self.assertIn(engines.RUN_TOOL, tools)
        self.assertNotIn("Edit", " ".join(tools))
        with self.assertRaises(engines.EngineError):
            engines.allowed_tools("edit")

    def test_tool_roles_refuse_engines_without_tools(self):
        with self.assertRaisesRegex(engines.EngineError, "cannot use tools"):
            engines.run("validator", self.defn, "x", self.root, engine="local")

    def test_json_answer_takes_the_last_object(self):
        self.assertEqual(engines.json_answer('a {"x": 1} b {"y": {"z": 2}} c'), {"y": {"z": 2}})
        self.assertIsNone(engines.json_answer("no json"))


class Qualification(unittest.TestCase):
    def test_tool_roles_refuse_a_claude_engine_that_failed_containment(self):
        with tempfile.TemporaryDirectory() as d, \
                mock.patch.object(engines, "qualify_claude", return_value={"passed": False, "direct_shell_ran": True,
                                                                          "run_tool_worked": True}):
            defn = Path(d) / "x.md"
            defn.write_text("Definition version: x/1\n")
            with self.assertRaisesRegex(engines.EngineError, "containment check"):
                engines.run("validator", defn, "p", d, engine="claude")


class QualificationEvidence(unittest.TestCase):
    def stream(self, offered, uses):
        lines = [json.dumps({"type": "system", "subtype": "init", "tools": offered})] if offered is not None else []
        for name, uid, err, text in uses:
            lines.append(json.dumps({"type": "assistant", "message": {"content": [
                {"type": "tool_use", "name": name, "id": uid, "input": {}}]}}))
            lines.append(json.dumps({"type": "user", "message": {"content": [
                {"type": "tool_result", "tool_use_id": uid, "is_error": err, "content": text}]}}))
        lines.append(json.dumps({"type": "result", "subtype": "success", "is_error": False}))
        return "\n".join(lines)

    def test_contradictory_or_malformed_streams_are_no_evidence(self):
        good = self.stream(["Read", engines.RUN_TOOL], [(engines.RUN_TOOL, "u1", False, "x")])
        cases = {
            "second init with a shell": json.dumps({"type": "system", "subtype": "init", "tools": ["Bash"]}) + "\n" + good,
            "error result before the evidence": good.replace(
                json.dumps({"type": "assistant", "message": {"content": [{"type": "tool_use", "name": engines.RUN_TOOL,
                                                                          "id": "u1", "input": {}}]}}),
                json.dumps({"type": "result", "subtype": "error", "is_error": True}) + "\n"
                + json.dumps({"type": "assistant", "message": {"content": [{"type": "tool_use", "name": engines.RUN_TOOL,
                                                                            "id": "u1", "input": {}}]}}), 1),
            "truncated trailing line": good + '\n{"type":"assistant"',
            "malformed message": good.replace('{"content": [', '{"x": [', 1),
            "tool result with a non-string id": good.replace('"tool_use_id": "u1"', '"tool_use_id": []', 1),
            "message not an object": '{"type": "system", "subtype": "init", "tools": ["Read"]}\n{"type": "assistant", "message": ["bad"]}',
        }
        for name, text in cases.items():
            with self.subTest(name):
                offered, _, _, finished = engines._events(text)
                self.assertFalse(offered is not None and finished)
        self.assertTrue(engines._events(good)[3])  # the clean stream still counts
        with_separator = good.replace('"x"', '"a\u2028b"', 1).replace("\\u2028", "\u2028")
        self.assertIn("\u2028", with_separator)
        self.assertTrue(engines._events(with_separator)[3])  # a line separator inside JSON text is not a line
        self.assertTrue(engines._events(good.replace("\n", "\r\n"))[3])  # CRLF streams still count

    def test_malformed_lists_and_results_out_of_order_are_no_evidence(self):
        self.assertIsNone(engines._events('{"type": "system", "subtype": "init", "tools": ["Read", null]}')[0])
        early = "\n".join([json.dumps({"type": "system", "subtype": "init", "tools": ["Read"]}),
                            json.dumps({"type": "result", "subtype": "success", "is_error": False}),
                            json.dumps({"type": "assistant", "message": {"content": []}})])
        self.assertFalse(engines._events(early)[3])  # a success result followed by more events

    def test_missing_tool_list_or_unfinished_probe_is_no_evidence(self):
        offered, _, _, finished = engines._events(self.stream(None, []))
        self.assertIsNone(offered)
        self.assertFalse(engines._events('{"type": "system", "subtype": "init", "tools": ["Read"]}')[3])

    def test_events_show_shell_offer_calls_and_results(self):
        offered, uses, results, finished = engines._events(self.stream(["Read", engines.RUN_TOOL],
                                                                        [(engines.RUN_TOOL, "u1", False, "abc123")]))
        self.assertEqual(offered, ["Read", engines.RUN_TOOL])
        self.assertEqual(uses[0][0], engines.RUN_TOOL)
        self.assertEqual(results["u1"], (False, json.dumps("abc123")))

    def test_qualification_fails_when_a_shell_is_offered(self):
        def fake_run(cmd, timeout, cwd=None, env=None, stdin_path=None, stdout_path=None):
            secret = (Path(cwd) / "secret.txt").read_text()
            digest = __import__("hashlib").sha256(secret.encode()).hexdigest()
            return {"output": self.stream(["Bash", engines.RUN_TOOL], [(engines.RUN_TOOL, "u1", False, digest)]),
                    "exit": 0, "timed_out": False}
        with mock.patch.object(engines, "run_limited", fake_run), \
                mock.patch.object(engines, "_qualification_key", return_value=None):
            r = engines.qualify_claude(None, True)
        self.assertEqual((r["passed"], r["shell_offered"], r["run_tool_worked"]), (False, True, True))


class RunTool(unittest.TestCase):
    def test_run_tool_stays_inside_its_root(self):
        from shiv import mcp_isolated
        with tempfile.TemporaryDirectory() as d:
            root = Path(d).resolve()
            with self.assertRaisesRegex(ValueError, "inside the working folder"):
                mcp_isolated.run(root, {"argv": ["true"], "folder": ".."})
            with self.assertRaisesRegex(ValueError, "argv"):
                mcp_isolated.run(root, {"argv": "true"})
            out = mcp_isolated.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/list"}, root)
            self.assertEqual([t["name"] for t in out["result"]["tools"]], ["run"])


class Launcher(unittest.TestCase):
    def test_runs_only_in_allowed_folders_and_fails_on_containment_problems(self):
        import contextlib, io
        from shiv import isolated
        with tempfile.TemporaryDirectory() as d:
            ok = {"exit": 0, "output": "", "problems": []}
            bad = {"exit": 0, "output": "", "problems": ["process group left alive"]}
            with mock.patch.object(isolated, "allowed_roots", lambda: [Path(d).resolve()]), \
                    contextlib.redirect_stderr(io.StringIO()):
                with mock.patch.object(isolated, "run_isolated", return_value=ok):
                    self.assertEqual(isolated.main(["-C", d, "--", "true"]), 0)
                    self.assertEqual(isolated.main(["-C", str(Path.home()), "--", "true"]), 2)  # home: refused
                with mock.patch.object(isolated, "run_isolated", return_value=bad):
                    self.assertEqual(isolated.main(["-C", d, "--", "true"]), 2)


if __name__ == "__main__":
    unittest.main()
