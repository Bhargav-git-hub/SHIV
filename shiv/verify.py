"""Verify OpenShiv end to end, phase by phase, through its real entry points.

  python3 -m shiv.verify            synthetic project in a throwaway runtime folder (no model calls)
  python3 -m shiv.verify --live     also this machine's setup: walls, knowledge, engine containment,
                                    one validator trial (a few model calls, about $0.40)

Prints one line per check and exits non-zero if any check fails.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
RESULTS = []


def check(phase, name, fn):
    t = time.monotonic()
    try:
        detail = fn()
        ok = True
    except Exception as exc:  # noqa: BLE001 - every failure is reported, the run goes on
        ok, detail = False, "%s: %s" % (type(exc).__name__, exc)
    RESULTS.append((phase, name, ok))
    print("%-4s %-10s %-52s %s (%.1fs)" % ("PASS" if ok else "FAIL", phase, name, str(detail or "")[:90],
                                           time.monotonic() - t), flush=True)
    return ok


def sh(*args, env, cwd=REPO, ok_codes=(0,)):
    r = subprocess.run([sys.executable, "-m"] + list(args), cwd=cwd, env=env, capture_output=True, text=True)
    if r.returncode not in ok_codes:
        raise RuntimeError("%s exited %d: %s" % (" ".join(args[:2]), r.returncode, (r.stdout + r.stderr)[-300:]))
    try:
        return json.loads(r.stdout)
    except ValueError:
        return r.stdout


def git(repo, *args):
    env = dict(os.environ, GIT_AUTHOR_NAME="v", GIT_AUTHOR_EMAIL="v@example.invalid",
               GIT_COMMITTER_NAME="v", GIT_COMMITTER_EMAIL="v@example.invalid")
    return subprocess.run(["git", "-C", str(repo)] + list(args), check=True, env=env, capture_output=True,
                          text=True).stdout.strip()


def synthetic_project(root):
    """A small package with its own tests, replay fixtures and a candidate change."""
    repo = root / "project"
    files = {
        "README.md": "demo\n",
        "lib/calc/src/calc/__init__.py": "def add(a, b):\n    return a + b\n",
        "lib/calc/src/calc/replay.py": ("import json, sys\nfrom pathlib import Path\nfrom calc import add\n"
                                        "a, b = map(int, (Path(sys.argv[1]) / 'in.txt').read_text().split())\n"
                                        "(Path(sys.argv[3]) / 'out.json').write_text(json.dumps({'sum': add(a, b)}))\n"),
        "lib/calc/tests/test_calc.py": ("import sys, unittest\nfrom pathlib import Path\n"
                                        "sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))\n"
                                        "from calc import add\n\nclass T(unittest.TestCase):\n"
                                        "    def test_add(self):\n        self.assertEqual(add(2, 3), 5)\n"),
        "lib/calc/tests/fixtures/a/in.txt": "1 2\n",
        "tests/__init__.py": "",
    }
    for rel, text in files.items():
        (repo / rel).parent.mkdir(parents=True, exist_ok=True)
        (repo / rel).write_text(text)
    git(repo, "init", "-q", "-b", "main")
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "base")
    base = git(repo, "rev-parse", "HEAD")
    (repo / "lib/calc/src/calc/__init__.py").write_text("def add(a, b):\n    return a + b\n\n\ndef sub(a, b):\n    return a - b\n")
    git(repo, "commit", "-qam", "add sub")
    return repo, base, git(repo, "rev-parse", "HEAD")


def offline(root):
    home = root / "home"
    env = dict(os.environ, SHIV_HOME=str(home), SHIV_AGENT_DIR=str(root / "claude-roles"))
    repo, base, cand = synthetic_project(root)

    # ---- setup and isolation (MUST EXECUTE 1, 4) ----
    check("setup", "setup on an empty runtime", lambda: sh("shiv.setup", env=env) and "runtime, config, hooks, links")
    check("setup", "isolation self-test passes", lambda: _isolation(home))

    # ---- phase 1: telemetry and monitor ----
    def telemetry():
        projects = root / "transcripts" / "p1"
        projects.mkdir(parents=True)
        (projects / "s1.jsonl").write_text(json.dumps({
            "type": "assistant", "sessionId": "s1", "uuid": "u1", "timestamp": "2026-01-01T00:00:00Z",
            "message": {"id": "m1", "model": "test-model", "role": "assistant", "content": [],
                        "usage": {"input_tokens": 3, "output_tokens": 5}}}) + "\n")
        sh("shiv.telemetry.collect", "--projects", str(root / "transcripts"), env=env)
        return "transcript collected"
    check("phase 1", "telemetry collects a transcript", telemetry)

    # ---- phase 2-3: runner flow, org rules, gates, mutation, integration ----
    state = {}

    def run_flow():
        r = sh("shiv.runner", "run-new", "--title", "verify", "--workspace", str(root), "--budget-tokens", "100000",
               "--budget-seconds", "3600", env=env)
        run = state["run"] = r["run"]
        add = lambda *a: sh("shiv.runner", "task-add", "--run", run, *a, env=env)["task"]
        ceo = add("--role", "orchestrator", "--title", "ceo", "--scope", "lib", "--budget-tokens", "50000",
                  "--budget-seconds", "1800")
        state.update(ceo=ceo,
                     coder=add("--role", "coder", "--title", "c", "--scope", "lib/calc", "--budget-tokens", "5000", "--budget-seconds", "60"),
                     tester=add("--role", "tester", "--title", "t", "--scope", "lib/calc", "--budget-tokens", "5000", "--budget-seconds", "60"),
                     validator=add("--role", "validator", "--title", "v", "--scope", "lib/calc", "--budget-tokens", "5000", "--budget-seconds", "60"),
                     evaluator=add("--role", "evaluator", "--title", "e", "--scope", "lib/calc", "--budget-tokens", "5000", "--budget-seconds", "60"))
        return "run %s, 5 tasks admitted" % run
    if not check("phase 2", "run, CEO and four functions admitted", run_flow):
        return

    def org_rule():
        r = subprocess.run([sys.executable, "-m", "shiv.runner", "task-add", "--run", state["run"], "--role", "coder",
                            "--title", "x", "--scope", "elsewhere", "--budget-tokens", "10", "--budget-seconds", "1"],
                           cwd=REPO, env=env, capture_output=True, text=True)
        if r.returncode != 2 or "refused" not in r.stdout:
            raise RuntimeError("an out-of-scope child was admitted")
        return "out-of-scope child refused"
    check("phase 3", "org rules refuse an out-of-scope child", org_rule)

    def gates():
        run = state["run"]
        g = lambda stage, task, verdict="pass", cand=None: sh(
            "shiv.runner", "gate", "--run", run, "--stage", stage, "--verdict", verdict, "--task", task,
            "--evidence", "verify", *(["--candidate", cand] if cand else []), env=env)
        adv = lambda stage, *a: sh("shiv.runner", "advance", "--run", run, "--stage", stage, *a, env=env)
        g("plan", state["ceo"])
        adv("build")
        g("build", state["coder"], cand=cand)
        adv("test")
        suite = root / "suite"
        suite.mkdir()
        (suite / "test_acc.py").write_text("import sys, unittest\nsys.path.insert(0, 'lib/calc/src')\nfrom calc import add, sub\n\n"
                                           "class A(unittest.TestCase):\n    def test_add(self):\n        self.assertEqual(add(1, 1), 2)\n\n"
                                           "    def test_sub(self):\n        self.assertEqual(sub(3, 1), 2)\n")
        sh("shiv.runner", "freeze", "--run", run, "--task", state["tester"], "--suite-dir", str(suite), env=env)
        t = sh("shiv.runner", "test", "--run", run, "--task", state["tester"], "--repo", str(repo), "--commit", cand, env=env)
        if not t.get("ok"):
            raise RuntimeError("frozen suite failed: %s" % t)
        adv("validate")
        g("validate", state["validator"], cand=cand)
        adv("evaluate")
        m = sh("shiv.runner", "mutate", "--run", run, "--task", state["evaluator"], "--repo", str(repo), "--commit", cand,
               "--target", "lib/calc/src/calc/__init__.py", "--limit", "6", env=env)
        agreement = root / "agreement.md"
        agreement.write_text("verify: synthetic agreement\n")
        adv("integrate", "--agreement", str(agreement))
        return "tests %d/%d, mutants caught %s" % (t["passed"], t["ran"], m.get("catch_rate"))
    check("phase 2", "plan→build→test→validate→evaluate→integrate", gates)

    def roles():
        out = sh("shiv.evals", "roles", env=env)
        return "%d run(s) scored" % len(out)
    check("phase 3", "role scores computed", roles)

    # ---- phase 4: project adapter ----
    def adapter():
        cfg = {"schema": "shiv-adapter/v1", "name": "verify", "repo": str(repo), "base": "verify-base",
               "worktree_root": str(root / "wt"), "records": str(root / "records"), "instructions": ["README.md"],
               "write_scope": ["lib/calc"], "protected": ["tests"], "pythons": [sys.executable],
               "suites": [{"cwd": "lib/calc", "discover": "tests", "package": "calc"}], "checks": [],
               "stages": [{"name": "offline", "kind": "offline"},
                          {"name": "replay", "kind": "replay", "cwd": "lib/calc", "env": {"PYTHONPATH": "src"},
                           "inputs": ["lib/calc/tests/fixtures/*/"], "expect": ["out.json"],
                           "command": ["{python}", "-m", "calc.replay", "{input}", "--out", "{out}"]},
                          {"name": "bench", "kind": "live", "runbook": str(root / "RUNBOOK.md")}]}
        f = root / "shiv-adapter.json"
        f.write_text(json.dumps(cfg))
        git(repo, "branch", "-f", "verify-base", base)  # the adapter's base: the commit before the change
        r = sh("shiv.runner", "run-new", "--title", "adapter", "--adapter", str(f), "--budget-tokens", "100000",
               "--budget-seconds", "3600", env=env)
        run = r["run"]
        ceo = sh("shiv.runner", "task-add", "--run", run, "--role", "orchestrator", "--title", "ceo", "--scope",
                 "lib/calc", "--budget-tokens", "1000", "--budget-seconds", "100", env=env)["task"]
        out = []
        for stage in ("offline", "replay", "bench"):
            s = sh("shiv.runner", "stage", "--run", run, "--task", ceo, "--name", stage, "--commit", cand, env=env)
            out.append("%s=%s" % (stage, s.get("verdict") or ("draft" if s.get("draft") else s)))
        wt = sh("shiv.runner", "worktree", "--run", run, "--task", ceo, "--branch", "verify/task", env=env)
        ws = sh("shiv.vscode", "open", "--run", run, "--no-open", env=env)
        sh("shiv.runner", "worktree-remove", "--run", run, "--path", wt["path"], env=env)
        if out[:2] != ["offline=pass", "replay=changed"] and out[:2] != ["offline=pass", "replay=pass"]:
            raise RuntimeError(", ".join(out))
        return ", ".join(out) + "; worktree + workspace ok"
    check("phase 4", "adapter stages, worktree, VS Code workspace", adapter)

    # ---- phase 5: definitions ----
    def tune():
        sh("shiv.tune", "install", env=env)
        st = sh("shiv.tune", "status", env=env)
        if not all(x["installed"] and x["tag"] for x in st):
            raise RuntimeError(st)
        return ", ".join("%s (%s)" % (x["name"], x["tag"]) for x in st)
    check("phase 5", "role definitions install with version tags", tune)

    # ---- MUST EXECUTE 2, 5 ----
    def knowledge():
        src = root / "kn"
        src.mkdir()
        (src / "rules.md").write_text("# Rules\nSee [more](more.md).\n")
        (src / "more.md").write_text("# More\n")
        cfg = json.loads((home / "config.json").read_text())
        cfg["knowledge"] = [{"glob": str(src / "rules.md"), "kind": "rules", "required": True, "root": str(src)}]
        (home / "config.json").write_text(json.dumps(cfg))
        b = sh("shiv.knowledge", "build", env=env)
        brief = sh("shiv.knowledge", "brief", env=env)
        return "%d indexed; brief %d lines" % (b["entries"], len(str(brief).splitlines()))
    check("must 2", "knowledge pack builds and briefs", knowledge)

    def monitor():
        import urllib.request
        from http.server import ThreadingHTTPServer
        import threading
        sys.path.insert(0, str(REPO))
        from shiv.monitor import control as ctl, server
        db = str(home / "shiv.db")
        c = ctl.Control(db=db, code="verify-code")
        srv = ThreadingHTTPServer(("127.0.0.1", 0), server.make_handler(db, "TOK", 0, c))
        port = srv.server_address[1]
        srv.RequestHandlerClass = server.make_handler(db, "TOK", port, c)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            base_url = "http://127.0.0.1:%d" % port
            for path in ("/?t=TOK", "/api/org?t=TOK", "/api/summary?t=TOK", "/api/runs?t=TOK", "/api/evals?t=TOK"):
                with urllib.request.urlopen(base_url + path) as r:
                    if r.status != 200:
                        raise RuntimeError(path)
            hdr = {"Content-Type": "application/json", "X-Shiv-Token": "TOK", "Origin": base_url}
            req = urllib.request.Request(base_url + "/api/control/signin", b'{"code": "verify-code"}', hdr)
            with urllib.request.urlopen(req) as r:
                csrf, cookie = json.loads(r.read())["csrf"], r.headers["Set-Cookie"].split(";")[0]
            hdr.update({"Cookie": cookie, "X-Shiv-CSRF": csrf})
            for action in ("pause", "resume"):
                body = json.dumps({"run": state["run"]}).encode()
                with urllib.request.urlopen(urllib.request.Request(base_url + "/api/control/act/" + action, body, hdr)) as r:
                    json.loads(r.read())
        finally:
            srv.shutdown()
        return "5 views served; sign-in, pause, resume"
    check("must 5", "monitor views and owner control", monitor)


def _isolation(home):
    r = subprocess.run([sys.executable, "-c", "from shiv.runner import procs; print(procs.qualified())"],
                       cwd=REPO, env=dict(os.environ, SHIV_HOME=str(home)), capture_output=True, text=True)
    if r.stdout.strip() != "True":
        raise RuntimeError(r.stdout + r.stderr[-300:])
    cases = json.loads((home / "isolation.json").read_text())
    last = list(cases.values())[-1]
    return "%s: %d/%d cases" % (last["backend"], sum(last["cases"].values()), len(last["cases"]))


def live():
    sys.path.insert(0, str(REPO))
    from shiv import engines, knowledge
    from shiv.monitor.control import walls_status

    def walls():
        w = walls_status()
        if not w.get("installed"):
            return "no walls on this machine"
        bad = [k for k, v in w.items() if k not in ("installed", "state") and v != "same as repo"]
        if bad:
            raise RuntimeError("wall copies differ: %s" % bad)
        return "installed; gates match the repo"
    check("live", "walls", walls)

    def kn():
        k = knowledge.check()
        if k["missing_required"]:
            raise RuntimeError(k)
        return "built %s; %d changed, %d removed" % (k["built"], len(k["changed"]), len(k["removed"]))
    check("live", "knowledge index current", kn)

    for prof in ("review", "edit"):
        def q(prof=prof):
            r = engines.qualify_claude(profile=prof)
            if not r["passed"]:
                raise RuntimeError(r)
            return "no shell offered or run; run tool works"
        check("live", "Claude engine containment (%s)" % prof, q)

    def trial():
        env = dict(os.environ)
        cases = sorted((Path(os.environ.get("SHIV_HOME", Path.home() / ".shiv")).expanduser() / "evals" / "validator").glob("*"))
        if not cases:
            return "no dev cases on this machine; skipped"
        tag = sh("shiv.evals", "trial-make", "--case-id", "v-dev-004", env=env)["trial"]
        sh("shiv.evals", "trial-run", "--trial", tag, "--engine", "claude", env=env)
        m = sh("shiv.evals", "trial-score", "--trial", tag, "--subject", "shiv-validator", "--agent-def",
               str(REPO / "roles" / "shiv-validator.md"), "--note", "shiv.verify live check", env=env)
        if m["validity"] != "valid" or not m.get("verdict_correct"):
            raise RuntimeError("%s verdict %s" % (m["validity"], m.get("verdict")))
        return "v-dev-004: right verdict, found %s/%s, false alarms %s" % (m["found"], m["planted"], m["false_alarms"] or "none")
    check("live", "validator trial through the engine", trial)


def main(argv=None):
    argv = argv or sys.argv[1:]
    print("OpenShiv verification (%s)" % time.strftime("%Y-%m-%d %H:%M"))
    with tempfile.TemporaryDirectory(prefix="shiv-verify-", dir=Path.home()) as d:  # under home: real sandbox rules
        offline(Path(d).resolve())
    if "--live" in argv:
        live()
    failed = [r for r in RESULTS if not r[2]]
    print("\n%d checks, %d failed" % (len(RESULTS), len(failed)))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
