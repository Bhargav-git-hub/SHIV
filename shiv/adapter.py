"""Project adapters: load and check a project's shiv-adapter.json (contract: docs/ADAPTERS.md).

  python3 -m shiv.adapter check FILE    validate and print the resolved adapter

The adapter lives in the project's workspace; nothing it names is copied into this repo.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import subprocess
import sys
from pathlib import Path, PurePosixPath

from shiv.runner.procs import run_isolated
from shiv.telemetry.collect import REPO_ROOT

SCHEMA = "shiv-adapter/v1"
TOP = {"schema", "name", "repo", "base", "worktree_root", "records", "instructions", "write_scope",
       "protected", "pythons", "suites", "checks", "stages"}
SUITE = {"cwd", "discover", "package"}
STAGE = {"offline": {"name", "kind"},
         "replay": {"name", "kind", "cwd", "env", "inputs", "command", "expect"},
         "live": {"name", "kind", "runbook"}}
PLACEHOLDERS = {"{python}", "{input}", "{out}"}


class AdapterError(Exception):
    pass


def rel(path, what, dot=False):
    """A clean relative POSIX path: not empty, not absolute, no '..'. Trailing slashes dropped.
    dot=True also allows '.' (the repo root, for working and test folders)."""
    p = PurePosixPath(str(path))
    if not str(path).strip() or p.is_absolute() or ".." in p.parts or (str(p) == "." and not dot):
        raise AdapterError("%s must be a relative path inside the repo: %r" % (what, path))
    return str(p)


def in_scope(path, prefixes):
    """True if path equals or sits under one of prefixes, compared by path component."""
    parts = PurePosixPath(path).parts
    return any(parts[:len(PurePosixPath(p).parts)] == PurePosixPath(p).parts for p in prefixes)


def _keys(d, allowed, what):
    if not isinstance(d, dict):
        raise AdapterError("%s must be an object" % what)
    extra = set(d) - allowed
    if extra:
        raise AdapterError("unknown field(s) in %s: %s" % (what, ", ".join(sorted(extra))))


def _strs(v, what):
    if not isinstance(v, list) or not all(isinstance(x, str) and x for x in v):
        raise AdapterError("%s must be a list of non-empty strings" % what)
    return v


def _git(repo, *args):
    return subprocess.run(["git", "--no-replace-objects", "-C", str(repo), "-c", "core.hooksPath=/dev/null"]
                          + list(args), capture_output=True, text=True)


def _outside(path, root):
    return path != root and root not in path.parents


def load(file):
    """Validate the adapter at file and return it resolved (absolute paths, base SHA, interpreter
    versions, file digest). Raises AdapterError on the first problem."""
    file = Path(file).expanduser().resolve()
    blob = file.read_bytes()
    try:
        a = json.loads(blob)
    except ValueError as exc:
        raise AdapterError("not JSON: %s" % exc)
    _keys(a, TOP, "the adapter")
    missing = TOP - set(a)
    if missing:
        raise AdapterError("missing field(s): %s" % ", ".join(sorted(missing)))
    if a["schema"] != SCHEMA:
        raise AdapterError("schema must be %s" % SCHEMA)
    out = {"file": str(file), "sha256": hashlib.sha256(blob).hexdigest(), "name": a["name"]}

    repo = Path(a["repo"]).expanduser().resolve()
    if _git(repo, "rev-parse", "--git-dir").returncode:
        raise AdapterError("repo is not a git repository: %s" % repo)
    sha = _git(repo, "rev-parse", "--verify", "--quiet", "%s^{commit}" % a["base"]).stdout.strip()
    if not sha:
        raise AdapterError("base %r does not resolve to a commit" % a["base"])
    out.update(repo=str(repo), base=a["base"], base_sha=sha)

    framework = REPO_ROOT.resolve()
    for key in ("worktree_root", "records"):
        p = Path(a[key]).expanduser().resolve()
        if not _outside(p, framework) or not _outside(framework, p):
            raise AdapterError("%s must not overlap the OpenShiv repo: %s" % (key, p))
        out[key] = str(p)
    if not _outside(Path(out["worktree_root"]), repo):
        raise AdapterError("worktree_root must be outside repo")

    def at_base(path, what, kind="tree"):
        if path == ".":
            return path
        got = _git(repo, "cat-file", "-t", "%s:%s" % (sha, path)).stdout.strip()
        if got != kind:
            raise AdapterError("%s %s is not a %s at base %s" % (what, path,
                               "folder" if kind == "tree" else "file", sha[:12]))
        return path

    out["instructions"] = [at_base(rel(p, "instruction"), "instruction", "blob")
                           for p in _strs(a["instructions"], "instructions")]
    out["write_scope"] = [rel(p, "write_scope") for p in _strs(a["write_scope"], "write_scope")]
    out["protected"] = [rel(p, "protected") for p in _strs(a["protected"], "protected")]
    if not out["write_scope"]:
        raise AdapterError("write_scope is empty")

    pythons, seen = [], {}
    for p in _strs(a["pythons"], "pythons"):
        if not Path(p).is_absolute() or not Path(p).is_file():
            raise AdapterError("python must be an absolute path to an interpreter: %s" % p)
        # The interpreter names itself: a launcher stub (e.g. /usr/bin/python3) and the binary it
        # starts must count as one interpreter. The probe runs isolated: the path is project input.
        v = run_isolated([p, "-I", "-c", "import os, sys; print('%d.%d.%d' % sys.version_info[:3]); "
                          "print(os.path.realpath(sys.executable))"], "/", [], 30, readable=[])
        lines = v["output"].splitlines()
        if v["exit"] or v["problems"] or len(lines) != 2:
            raise AdapterError("python %s does not run" % p)
        version, real = lines
        if real in seen:
            raise AdapterError("pythons %s and %s are the same interpreter (%s)" % (seen[real], p, real))
        seen[real] = p
        pythons.append({"path": p, "real": real, "version": version})
    if not pythons:
        raise AdapterError("pythons is empty")
    out["pythons"] = pythons

    if not isinstance(a["suites"], list) or not a["suites"]:
        raise AdapterError("suites must be a non-empty list")
    out["suites"] = []
    for i, s in enumerate(a["suites"]):
        _keys(s, SUITE, "suites[%d]" % i)
        cwd = at_base(rel(s.get("cwd", ""), "suites[%d].cwd" % i, dot=True), "suite folder")
        disc = rel(s.get("discover", ""), "suites[%d].discover" % i, dot=True)
        at_base(str(PurePosixPath(cwd) / disc), "suite tests folder")
        pkg = s.get("package")
        if pkg is not None and not (isinstance(pkg, str) and pkg.isidentifier()):
            raise AdapterError("suites[%d].package must be a top-level module name" % i)
        out["suites"].append({"cwd": cwd, "discover": disc, "package": pkg})

    if not isinstance(a["checks"], list):
        raise AdapterError("checks must be a list of argv lists")
    out["checks"] = [_strs(c, "checks[%d]" % i) for i, c in enumerate(a["checks"])]
    if any(not c for c in out["checks"]):
        raise AdapterError("a check must have at least one argument")

    stages, names = [], set()
    if not isinstance(a["stages"], list) or not a["stages"]:
        raise AdapterError("stages must be a non-empty list")
    for i, st in enumerate(a["stages"]):
        what = "stages[%d]" % i
        if not isinstance(st, dict) or st.get("kind") not in STAGE:
            raise AdapterError("%s.kind must be one of %s" % (what, sorted(STAGE)))
        _keys(st, STAGE[st["kind"]], what)
        name = st.get("name")
        if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z0-9_.-]+", name) or name in names:
            raise AdapterError("%s.name must be unique and use only letters, digits, '.', '_', '-'" % what)
        names.add(name)
        st = dict(st)
        if st["kind"] == "replay":
            st["cwd"] = at_base(rel(st.get("cwd", ""), what + ".cwd", dot=True), "replay folder")
            env = st.get("env", {})
            if not isinstance(env, dict) or not all(isinstance(k, str) and isinstance(v, str)
                                                    for k, v in env.items()):
                raise AdapterError("%s.env must map strings to strings" % what)
            st["env"] = env
            cmd = _strs(st.get("command"), what + ".command")
            tokens = {t for x in cmd for t in re.findall(r"\{[^{}]*\}", x)}  # placeholders may sit inside an argument
            if tokens - PLACEHOLDERS or not {"{input}", "{out}"} <= tokens:
                raise AdapterError("%s.command needs {input} and {out}; only %s are allowed"
                                   % (what, sorted(PLACEHOLDERS)))
            # Globs; a trailing '/' (folders only) is kept.
            st["inputs"] = [x if x.startswith(("/", "~")) else rel(x, what + ".inputs") + "/" * x.endswith("/")
                            for x in _strs(st.get("inputs"), what + ".inputs")]
            st["expect"] = [rel(x, what + ".expect") for x in _strs(st.get("expect", []), what + ".expect")]
        elif st["kind"] == "live":
            if not isinstance(st.get("runbook"), str):
                raise AdapterError("%s.runbook must name the owner's runbook file" % what)
            st["runbook"] = str(Path(st["runbook"]).expanduser())
        stages.append(st)
    if stages[0]["kind"] != "offline":
        raise AdapterError("the first stage must be the offline stage")
    out["stages"] = stages
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(prog="shiv.adapter")
    ap.add_argument("cmd", choices=["check"])
    ap.add_argument("file")
    a = ap.parse_args(argv)
    try:
        print(json.dumps(load(a.file), indent=1))
    except (AdapterError, OSError) as exc:
        print(json.dumps({"refused": str(exc)}))
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
