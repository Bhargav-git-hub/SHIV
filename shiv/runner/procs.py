"""Subprocesses with hard wall-clock budgets: Codex (read-only) and sandboxed test runs.

Every child starts in its own process group; on timeout the whole group gets SIGTERM, then SIGKILL,
and the result says so. Test runs use a detached git worktree at a pinned commit, a scrubbed
environment (no inherited secrets, minimal PATH, throwaway HOME) and, on macOS, sandbox-exec with
network denied.
"""
from __future__ import annotations

import hashlib
import json
import os
import platform
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unicodedata
from contextlib import contextmanager
from pathlib import Path

CODEX_CMD = ["codex", "exec", "--ignore-user-config", "--disable", "apps", "--sandbox", "read-only",
             "--skip-git-repo-check", "-c", 'model_reasoning_effort="high"']
SANDBOX = "/usr/bin/sandbox-exec"
NO_NET = "(version 1)(allow default)(deny network*)"


def sha256_file(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def sha256_tree(root):
    """Hash of every file under root (relative path + content), order-independent."""
    h = hashlib.sha256()
    for p in sorted(Path(root).rglob("*")):
        if p.is_file() and "__pycache__" not in p.parts:
            h.update(str(p.relative_to(root)).encode() + b"\0" + p.read_bytes() + b"\0")
    return h.hexdigest()


CURRENT_RUN = None  # set by the runner and the eval harness, so the monitor can stop a run's processes


def _registry():
    from shiv.telemetry.collect import SHIV_HOME
    d = SHIV_HOME / "procs"
    d.mkdir(parents=True, exist_ok=True, mode=0o700)
    return d


def _started(pid):
    """The process's start time as the OS reports it (guards against a reused pid), or None."""
    r = subprocess.run(["ps", "-o", "lstart=", "-p", str(pid)], capture_output=True, text=True)
    return r.stdout.strip() or None


def live():
    """Processes the runner launched that are still running, with the run they belong to."""
    out = []
    for f in sorted(_registry().glob("*.json")):
        try:
            e = json.loads(f.read_text())
        except (OSError, ValueError):
            continue
        if _started(e["pid"]) == e["started"]:
            out.append(e)
        else:
            f.unlink(missing_ok=True)  # gone (or the pid now belongs to something else)
    return out


def stop(pid):
    """Stop a process group the runner launched. Refused for anything not in the registry or whose
    start time no longer matches (the pid was reused)."""
    e = next((x for x in live() if x["pid"] == int(pid)), None)
    if e is None:
        raise ValueError("pid %s is not a live process the runner launched" % pid)
    def group_alive():
        try:
            os.killpg(e["pid"], 0)
            return True
        except ProcessLookupError:
            return False
        except PermissionError:
            return True  # something is there; not ours to call gone
    for sig in (signal.SIGTERM, signal.SIGKILL):  # the whole group: a helper can outlive its leader
        if not group_alive():
            break
        try:
            os.killpg(e["pid"], sig)
        except ProcessLookupError:
            break
        for _ in range(20):
            if not group_alive():
                break
            time.sleep(0.1)
    gone = not group_alive()
    return {"pid": e["pid"], "run": e.get("run"), "stopped": gone,
            "note": ("the process group is gone; a process that left the group is not tracked" if gone
                     else "the process group is still running after TERM and KILL")}


def run_limited(cmd, timeout, cwd=None, env=None, stdin_path=None, stdout_path=None):
    """Run cmd with a hard timeout on its whole process group. Returns a result dict."""
    start = time.monotonic()
    stdin = open(stdin_path, "rb") if stdin_path else subprocess.DEVNULL
    stdout = open(stdout_path, "wb") if stdout_path else subprocess.PIPE
    try:
        proc = subprocess.Popen(cmd, cwd=cwd, env=env, stdin=stdin, stdout=stdout,
                                stderr=subprocess.STDOUT, start_new_session=True)
        entry = None
        try:  # the registry is for the monitor's stop button; never let it break a run
            entry = _registry() / ("%d.json" % proc.pid)
            entry.write_text(json.dumps({"pid": proc.pid, "started": _started(proc.pid), "run": CURRENT_RUN,
                                         "cmd": [Path(str(c)).name for c in cmd[:4]],
                                         "since": time.strftime("%Y-%m-%d %H:%M:%S")}))
        except OSError:
            entry = None
        timed_out = False
        try:
            out, _ = proc.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            timed_out = True
            for sig in (signal.SIGTERM, signal.SIGKILL):
                try:
                    os.killpg(proc.pid, sig)
                except ProcessLookupError:
                    break
                try:
                    out, _ = proc.communicate(timeout=5)
                    break
                except subprocess.TimeoutExpired:
                    continue
        # Verify the group is gone (cancellation check).
        try:
            os.killpg(proc.pid, 0)
            group_alive = True
        except (ProcessLookupError, PermissionError):
            group_alive = False
    finally:
        if entry is not None:
            entry.unlink(missing_ok=True)
        if stdin_path:
            stdin.close()
        if stdout_path:
            stdout.close()
    output = (Path(stdout_path).read_bytes() if stdout_path else (out or b"")).decode("utf-8", "replace")
    return {"exit": proc.returncode, "timed_out": timed_out, "group_alive_after": group_alive,
            "seconds": round(time.monotonic() - start, 1), "output": output}


def run_codex(prompt_path, out_path, log_path, timeout, workdir=None):
    """Read-only Codex run on a prompt file. Succeeds only if exit 0 and out_path is non-empty.

    workdir: the only folder Codex is pointed at (-C); give it a folder holding just the spec and
    interface, never the candidate's worktree.
    """
    cmd = CODEX_CMD + (["-C", str(workdir)] if workdir else []) + ["-o", str(out_path), "-"]
    res = run_limited(cmd, timeout, stdin_path=prompt_path, stdout_path=log_path)
    m = re.search(r"tokens used\s*\n\s*([\d,]+)", res["output"])
    out = Path(out_path)
    ok = res["exit"] == 0 and not res["timed_out"] and out.exists() and out.stat().st_size > 0
    return {"ok": ok, "exit": res["exit"], "timed_out": res["timed_out"],
            "group_alive_after": res["group_alive_after"], "seconds": res["seconds"],
            "tokens": int(m.group(1).replace(",", "")) if m else None,
            "prompt_sha256": sha256_file(prompt_path),
            "out_sha256": sha256_file(out) if out.exists() else None}


def extract_python(text):
    """The single ```python block of a Codex answer (the suite). Error if not exactly one."""
    blocks = re.findall(r"```python\n(.*?)```", text, re.S)
    if len(blocks) != 1:
        raise ValueError("expected exactly one python block, found %d" % len(blocks))
    return blocks[0]


@contextmanager
def pinned_worktree(repo, commit):
    tmp = Path(tempfile.mkdtemp(prefix="shiv-wt-"))
    wt = tmp / "wt"
    subprocess.run(["git", "-C", str(repo), "worktree", "add", "--detach", str(wt), commit],
                   check=True, capture_output=True)
    try:
        yield wt
    finally:
        subprocess.run(["git", "-C", str(repo), "worktree", "remove", "--force", str(wt)],
                       capture_output=True)
        shutil.rmtree(tmp, ignore_errors=True)


def clean_env(home):
    return {"PATH": "/usr/bin:/bin", "HOME": str(home), "LANG": "en_US.UTF-8",
            "PYTHONDONTWRITEBYTECODE": "1", "TMPDIR": str(home)}


def expected_tests(suite_dir):
    """Test ids the frozen suite defines (static AST scan, independent of the run's own report)."""
    import ast
    ids = set()
    for path in sorted(Path(suite_dir).rglob("test*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in tree.body:
            if isinstance(node, ast.ClassDef):
                for item in node.body:
                    if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)) and item.name.startswith("test"):
                        ids.add("%s.%s" % (node.name, item.name))
    return ids


class IsolationError(Exception):
    pass


def _sbpl_str(path):
    """A path as the body of an SBPL string literal."""
    return str(path).replace("\\", "\\\\").replace('"', '\\"')


HOME_REAL = Path.home().resolve()
BWRAP = shutil.which("bwrap") or "/usr/bin/bwrap"


def _sbpl(writable, network=False, fork=True, readable=()):
    """macOS sandbox profile. Denied: network (unless network=True),
    IOKit, device access beyond what Python needs, service lookups beyond two, reads anywhere under
    the user's home except `readable` and `writable`, and writes outside `writable`."""
    q = lambda paths: " ".join('(subpath "%s")' % _sbpl_str(Path(x).resolve()) for x in paths)
    dev = " ".join('(literal "/dev/%s")' % d for d in ("null", "zero", "dtracehelper"))
    net = "" if network else "(deny network*)"
    reads = '(deny file-read* (subpath "%s"))' % _sbpl_str(HOME_REAL)
    allowed = [Path(x).resolve() for x in list(readable) + list(writable)]
    if allowed:
        reads += "(allow file-read* %s)" % q(allowed)
        # stat (not list) each folder between home and an allowed path: tools such as git resolve
        # the real path of every parent
        parents = sorted({str(a) for x in allowed for a in [x] + list(x.parents)
                          if a == HOME_REAL or HOME_REAL in a.parents} - {str(x) for x in allowed})
        if parents:
            reads += "(allow file-read-metadata %s)" % " ".join('(literal "%s")' % _sbpl_str(a) for a in parents)
    return ("(version 1)(allow default)" + net
            + "(deny iokit-open)(deny mach-lookup)(allow mach-lookup"
            ' (global-name "com.apple.system.notification_center")'
            ' (global-name "com.apple.system.opendirectoryd.libinfo"))'
            '(deny file-read* (subpath "/dev"))(allow file-read* %s (literal "/dev/random")'
            ' (literal "/dev/urandom") (subpath "/dev/fd"))' % dev
            + reads
            + "(deny file-write*)(allow file-write* %s %s)" % (q(writable), dev)
            + ("" if fork else "(deny process-fork)"))


def _bwrap(writable, network=False, readable=()):
    """Linux bubblewrap: a fresh mount, pid, IPC and network namespace with only system folders
    (read-only), `readable` (read-only) and `writable` bound; descendants die with the sandbox.
    shortcut: process creation is not forbidden (the pid namespace ends every descendant instead)."""
    args = [BWRAP, "--unshare-all", "--die-with-parent", "--new-session", "--proc", "/proc",
            "--dev", "/dev", "--tmpfs", "/tmp"]
    for d in ("/usr", "/bin", "/sbin", "/lib", "/lib64", "/etc"):
        args += ["--ro-bind-try", d, d]
    for d in readable:
        args += ["--ro-bind", str(Path(d).resolve()), str(Path(d).resolve())]
    for d in writable:
        args += ["--bind", str(Path(d).resolve()), str(Path(d).resolve())]
    if network:
        args += ["--share-net"]
    return args


def _backend():
    if sys.platform == "darwin" and Path(SANDBOX).exists():
        return "sandbox-exec"
    if sys.platform.startswith("linux") and Path(BWRAP).exists():
        return "bwrap"
    return None


def _wrap(cmd, writable, network=False, fork=True, readable=()):
    """cmd wrapped by this platform's backend, without the qualification check (self-test only)."""
    b = _backend()
    readable = list(readable)
    exe = Path(cmd[0])
    if exe.is_absolute() and HOME_REAL in exe.resolve().parents:
        prefix = exe.resolve().parents[1]  # an interpreter installed under home, e.g. ~/.pyenv/versions/X
        if (prefix / "lib").is_dir():
            readable.append(prefix)
    if b == "sandbox-exec":
        return [SANDBOX, "-p", _sbpl(writable, network, fork, readable)] + cmd
    if b == "bwrap":
        return _bwrap(writable, network, readable) + ["--"] + cmd
    raise IsolationError("no isolation backend on %s: refusing to run project code (supported: macOS "
                         "sandbox-exec, Linux bwrap; Windows through WSL2)" % sys.platform)


def _qualification_key():
    b = _backend()
    if b is None:
        return None
    binary = Path(SANDBOX if b == "sandbox-exec" else BWRAP)
    st = binary.stat()
    profile = _sbpl(["/W"], False, True, ["/R"]) if b == "sandbox-exec" else " ".join(_bwrap(["/W"], False, ["/R"])[1:])
    return hashlib.sha256(json.dumps([b, str(binary), st.st_size, int(st.st_mtime), platform.release(),
                                      profile, SELFTEST_VERSION]).encode()).hexdigest()


SELFTEST_VERSION = 3
_QUALIFIED = set()


def qualified():
    """True once this machine's backend passed the self-test for the current profile (recorded in
    $SHIV_HOME/isolation.json; any change to the backend or profile means a new self-test)."""
    key = _qualification_key()
    if key is None or key in _QUALIFIED:
        return key is not None
    from shiv.telemetry.collect import SHIV_HOME
    rec = SHIV_HOME / "isolation.json"
    def read():
        try:
            data = json.loads(rec.read_text())
            return {k: v for k, v in data.items() if isinstance(v, dict) and isinstance(v.get("passed"), bool)}
        except (OSError, ValueError, AttributeError):
            return {}
    if read().get(key, {}).get("passed") is True:
        _QUALIFIED.add(key)
        return True
    result = selftest()
    data = read()
    data[key] = result
    rec.parent.mkdir(parents=True, exist_ok=True)
    tmp = rec.with_suffix(".tmp%d" % os.getpid())
    tmp.write_text(json.dumps(data, indent=1))
    tmp.replace(rec)
    if result["passed"]:
        _QUALIFIED.add(key)
    return result["passed"]


def isolate(cmd, writable, network=False, fork=True, readable=()):
    """cmd wrapped in this platform's isolation backend. Refuses where there is no backend or the
    backend has not passed its self-test on this machine: project code never runs unisolated."""
    if not qualified():
        raise IsolationError("the isolation backend did not pass its self-test (see $SHIV_HOME/isolation.json)")
    return _wrap(cmd, writable, network, fork, readable)


def selftest():
    """Check the backend's guarantees with synthetic probes. Returns {"passed", "backend", "cases"}."""
    import socket
    import threading
    py = sys.executable
    base = Path(tempfile.mkdtemp(prefix=".sst", dir=HOME_REAL))  # under home (canary); short (socket path)
    scratch = Path(tempfile.mkdtemp(prefix="shiv-selftest-"))
    tree, secret = base / "tree", base / "secret"
    tree.mkdir()
    secret.mkdir()
    (tree / "file.txt").write_text("tree")
    (secret / "canary.txt").write_text("canary")
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(5)
    port = srv.getsockname()[1]
    def accept():
        try:
            while True:
                srv.accept()
        except OSError:
            pass  # the listener was closed
    threading.Thread(target=accept, daemon=True).start()
    unix_path = str(tree / "s.sock")  # visible to the sandboxed child: only the backend can refuse it
    usock = socket.socket(socket.AF_UNIX)
    try:
        usock.bind(unix_path)
        usock.listen(1)
    except OSError:
        unix_path = None

    def run(code, network=False, fork=True, readable=(tree,), raw=False):
        cmd = [py, "-I", "-c", code]
        r = run_limited(cmd if raw else _wrap(cmd, [scratch], network, fork, readable), 30, cwd=str(tree),
                        env=clean_env(scratch))
        return r["exit"] == 0 and not r["timed_out"]

    def refused(code, **kw):
        """Refused inside the sandbox AND allowed outside it, so the refusal is the sandbox's doing."""
        return run(code, raw=True) and not run(code, **kw)

    connect = "import socket; socket.create_connection(('127.0.0.1', %d), timeout=3)" % port
    cases = {
        "home canary unreadable": refused("open(%r).read()" % str(secret / "canary.txt")),
        "tree readable": run("open('file.txt').read()"),
        "tree not writable": refused("open('probe.txt', 'w').write('x')"),
        "scratch writable": run("open(%r, 'w').write('x')" % str(scratch / "ok.txt")),
        "network refused": refused(connect),
        "unix socket refused": bool(unix_path) and refused(
            "import socket; s = socket.socket(socket.AF_UNIX); s.connect(%r)" % unix_path),
        "device read refused": not run("open('/dev/disk0', 'rb').read(1)") if Path("/dev/disk0").exists() else True,
        "process creation refused when asked": refused(
            "import subprocess; subprocess.run([%r, '-c', 'pass'], check=True)" % py, fork=False),
    }
    group = run_limited(_wrap([py, "-I", "-c", "import subprocess, time; subprocess.Popen([%r, '-c', "
                               "'import time; time.sleep(60)']); time.sleep(60)" % py], [scratch]), 2,
                        cwd=str(tree), env=clean_env(scratch))
    cases["descendants gone after timeout"] = group["timed_out"] and not group["group_alive_after"]
    srv.close()
    usock.close()
    shutil.rmtree(base, ignore_errors=True)
    shutil.rmtree(scratch, ignore_errors=True)
    if _backend() == "bwrap":  # no per-process fork switch: the pid namespace is the guarantee
        cases.pop("process creation refused when asked")
    return {"passed": all(cases.values()), "backend": _backend(), "cases": cases,
            "at": time.strftime("%Y-%m-%dT%H:%M:%S%z")}


def _ensure(d):
    Path(d).mkdir(parents=True, exist_ok=True)
    return d


def extract_tree(repo, sha, dest):
    """Write the files of commit sha into dest straight from git objects. Nothing is checked out,
    so no hook, filter or attribute runs. Symlinks and submodules are refused. Returns the tree
    hash (sha256_tree)."""
    git = ["git", "--no-replace-objects", "-C", str(repo), "-c", "core.hooksPath=/dev/null"]
    listing = subprocess.run(git + ["ls-tree", "-r", "-z", "--full-tree", sha], check=True,
                             capture_output=True).stdout
    entries, seen = [], {}
    for rec in filter(None, listing.split(b"\0")):
        meta, path = rec.split(b"\t", 1)
        mode, kind, oid = meta.split()
        rel = os.fsdecode(path)
        if mode not in (b"100644", b"100755"):
            raise ValueError("commit %s has a %s at %s: not supported"
                             % (sha[:12], "symlink" if mode == b"120000" else kind.decode(), rel))
        parts = rel.split("/")
        if rel.startswith("/") or ".." in parts:
            raise ValueError("unsafe path in commit %s: %s" % (sha[:12], rel))
        # On a case-insensitive volume two names that differ only in case are one file: refuse,
        # or the tree on disk would not be the commit.
        for k in range(1, len(parts) + 1):
            # macOS volumes ignore case and Unicode normalization: compare names the same way
            key = unicodedata.normalize("NFD", unicodedata.normalize("NFD", "/".join(parts[:k])).casefold())
            name = "/".join(parts[:k])
            if seen.setdefault(key, name) != name:
                raise ValueError("commit %s has %s and %s, which differ only in case"
                                 % (sha[:12], seen[key], name))
        entries.append((mode, oid, rel))
    data = subprocess.run(git + ["cat-file", "--batch"], check=True, capture_output=True,
                          input=b"".join(oid + b"\n" for _, oid, _ in entries)).stdout
    pos = 0
    for mode, _, rel in entries:
        nl = data.index(b"\n", pos)
        size = int(data[pos:nl].split()[2])
        target = Path(dest) / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data[nl + 1:nl + 1 + size])
        if mode == b"100755":
            target.chmod(0o755)
        pos = nl + 1 + size + 1
    return sha256_tree(dest)


def run_isolated(cmd, cwd, writable, timeout, env=None, network=False, fork=True, readable=None):
    """Run cmd isolated, from cwd, with a throwaway HOME and TMPDIR (always writable) plus
    `writable`. A timeout or a process left alive is a problem. fork=False forbids creating
    processes, so nothing can outlive cmd (used where outputs are hashed after it exits)."""
    home = Path(tempfile.mkdtemp(prefix="shiv-home-"))
    try:
        res = run_limited(isolate(cmd, list(writable) + [home], network, fork,
                                  [cwd] if readable is None else readable), timeout, cwd=str(cwd),
                          env=dict(clean_env(home), **(env or {})))
    finally:
        shutil.rmtree(home, ignore_errors=True)
    res["problems"] = (["timeout"] if res["timed_out"] else []) + (
        ["process group left alive"] if res["group_alive_after"] else [])
    return res


PROJECT_UNITTEST = ("import sys, unittest; sys.path.insert(0, ''); "
                    "unittest.main(module=None, argv=['python -m unittest', 'discover', '-s', sys.argv[1], '-v'])")


def run_unittest(wt, test_dir, timeout, network=False, expected=None, python=None, cwd=None,
                 top=True, writable_tree=True):
    """unittest discovery in wt/test_dir: clean env, writes confined to the worktree and a temp
    HOME, network denied unless allowed. The verdict is cross-checked against the expected test
    ids; zero tests, discovery errors, missing tests and abnormal exits are errors.

    Known limit: the candidate code runs in the same interpreter as unittest, so a hostile
    candidate could forge the report. The expected-id cross-check narrows this; a separate
    harness process is the next step if candidates become untrusted.

    Project suites pass python (an interpreter path), cwd (folder inside wt), top=False (discover
    as the project's own CI does) and writable_tree=False (only the throwaway HOME is writable).
    """
    home = Path(tempfile.mkdtemp(prefix="shiv-home-"))
    # -B: never write bytecode. (-I ignores PYTHONDONTWRITEBYTECODE, and a cached .pyc with the
    # same source size and mtime second would run stale code, e.g. for a same-size mutant.)
    if writable_tree:  # an extracted project tree is fresh, and its tracked files are not ours to delete
        for cache in Path(wt).rglob("__pycache__"):
            shutil.rmtree(cache, ignore_errors=True)
    if top:
        cmd = [python or sys.executable, "-I", "-B", "-m", "unittest", "discover", "-s", test_dir, "-t", ".", "-v"]
    else:
        # A project suite runs as its CI does (working folder importable), but the standard
        # library's unittest is imported first, so a project module named unittest cannot replace it.
        cmd = [python or sys.executable, "-I", "-B", "-c", PROJECT_UNITTEST, test_dir]
    try:
        cmd = isolate(cmd, [wt, home] if writable_tree else [home], network, readable=[wt])
        res = run_limited(cmd, timeout, cwd=str(Path(wt) / (cwd or "")), env=clean_env(home))
    finally:
        shutil.rmtree(home, ignore_errors=True)
    out = res["output"]
    ran = re.search(r"^Ran (\d+) tests?", out, re.M)
    ran = int(ran.group(1)) if ran else 0
    def _id(name, ident):
        parts = ident.split(".")
        return "%s.%s" % (parts[-2] if parts[-1] == name and len(parts) >= 2 else parts[-1], name)
    # Seen = any verbose line that starts with a test; failed = unittest's own FAIL/ERROR headers.
    # (A failing subTest leaves the verbose line without a final status, so statuses are not parsed.)
    seen = {_id(n, i) for n, i in re.findall(r"^(\w+) \(([\w.]+)\)", out, re.M)}
    failed_ids = {_id(n, i) for n, i in re.findall(r"^(?:FAIL|ERROR): (\w+) \(([\w.]+)\)", out, re.M)}
    discovery_error = "_FailedTest" in out or "ImportError" in out and ran == 0
    problems = []
    if ran == 0:
        problems.append("no tests ran")
    if discovery_error:
        problems.append("discovery/import error")
    if res["timed_out"]:
        problems.append("timeout")
    if res["group_alive_after"]:
        problems.append("process group left alive")
    summary = re.search(r"^(?:OK|FAILED) \((.*)\)$", out, re.M)
    counts = dict((k.strip(), int(v)) for k, v in re.findall(r"([a-z ]+)=(\d+)", summary.group(1))) \
        if summary else {}
    missing = sorted((expected or set()) - seen)
    if expected is not None and (missing or ran != len(expected)):
        problems.append("ran %d of %d expected tests" % (ran, len(expected)))
    failed = sorted(failed_ids)
    passed = max(ran - len(failed), 0)
    ok = res["exit"] == 0 and not problems and not failed
    return {"ok": ok, "ran": ran, "passed": passed, "failed": failed, "missing": missing,
            "problems": problems, "exit": res["exit"], "timed_out": res["timed_out"],
            "group_alive_after": res["group_alive_after"], "seconds": res["seconds"],
            "skipped": counts.get("skipped", 0), "expected_failures": counts.get("expected failures", 0),
            "python": python or sys.executable, "sandboxed": True, "network": bool(network),
            "output_tail": out[-3000:]}


def run_suite(repo, commit, suite_dir, timeout, network=False, overrides=None):
    """Copy a frozen suite into a fresh worktree at commit and run it.

    overrides: {relative path: source text} written over the checkout first (used for mutants).
    The suite lands in tests_acceptance/ so it cannot collide with the coder's own tests.
    """
    with pinned_worktree(repo, commit) as wt:
        dest = wt / "tests_acceptance"
        shutil.copytree(suite_dir, dest, dirs_exist_ok=True)
        (dest / "__init__.py").touch()
        for rel, text in (overrides or {}).items():
            (wt / rel).write_text(text, encoding="utf-8")
        return run_unittest(wt, "tests_acceptance", timeout, network, expected_tests(suite_dir))
