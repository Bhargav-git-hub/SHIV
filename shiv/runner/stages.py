"""Project stages from an adapter (docs/ADAPTERS.md): offline, replay and live, plus the check
that guards integration. Project code always runs isolated (procs.isolate) on a tree written
straight from git objects, and the tree is re-hashed before every step.
"""
from __future__ import annotations

import glob
import hashlib
import json
import os
import shutil
import subprocess
import tempfile
from pathlib import Path

from shiv.adapter import in_scope
from shiv.runner.procs import extract_tree, run_isolated, run_unittest, sha256_file, sha256_tree
from shiv.runner.store import RUNS_DIR
from shiv.telemetry.collect import SHIV_HOME

CACHE = SHIV_HOME / "cache" / "replay"


class StageError(Exception):
    pass


def _digest(obj):
    return hashlib.sha256(json.dumps(obj, sort_keys=True).encode()).hexdigest()


def git(repo, *args, text=True):
    return subprocess.run(["git", "--no-replace-objects", "-C", str(repo), "-c", "core.hooksPath=/dev/null"]
                          + list(args), capture_output=True, text=text)


def check_candidate(adapter, sha):
    """A stageable commit is the run's base or a descendant of it."""
    full = git(adapter["repo"], "rev-parse", "--verify", "--quiet", sha + "^{commit}").stdout.strip()
    if not full:
        raise StageError("unknown commit %s" % sha)
    if git(adapter["repo"], "merge-base", "--is-ancestor", adapter["base_sha"], full).returncode:
        raise StageError("%s does not descend from the run's base %s" % (full[:12], adapter["base_sha"][:12]))
    return full


def tree(run_id, adapter, sha):
    """The commit's files, extracted once per run and verified on every later use."""
    d = RUNS_DIR / run_id / "trees" / sha
    marker = d.with_suffix(".sha256")
    if d.is_dir() and marker.is_file():
        verify(d)
        return d
    shutil.rmtree(d, ignore_errors=True)
    d.mkdir(parents=True)
    marker.write_text(extract_tree(adapter["repo"], sha, d))
    return d


def verify(d):
    if sha256_tree(d) != Path(d).with_suffix(".sha256").read_text():
        raise StageError("tree %s changed since it was extracted" % Path(d).name[:12])


def offline(run_id, adapter, sha, timeout=600):
    """Every suite on every interpreter, then every check. Nothing may write to the tree."""
    t = tree(run_id, adapter, sha)
    first = adapter["pythons"][0]["path"]
    suites, checks = [], []
    for s in adapter["suites"]:
        for py in adapter["pythons"]:
            verify(t)
            r = run_unittest(t, s["discover"], timeout, python=py["path"], cwd=s["cwd"], top=False,
                             writable_tree=False)
            problems = list(r["problems"])
            if s["package"]:
                # The bare interpreter must not find the package, so the tests import the tree's copy.
                found = run_isolated([py["path"], "-I", "-c", "import importlib.util as u, sys; "
                                      "sys.exit(3 if u.find_spec(%r) else 0)" % s["package"]], "/", [], 60,
                                     readable=[])
                if found["exit"] == 3:
                    problems.append("%s is importable outside the tree in %s" % (s["package"], py["version"]))
                elif found["exit"] != 0 or found["problems"]:
                    problems.append("the import probe for %s failed in %s" % (s["package"], py["version"]))
            suites.append({"suite": s["cwd"], "discover": s["discover"], "python": py["version"],
                           "python_path": py["real"], "ran": r["ran"],
                           "failed": r["failed"], "skipped": r["skipped"],
                           "expected_failures": r["expected_failures"], "problems": problems,
                           "ok": r["ok"] and not problems, "seconds": r["seconds"]})
    for argv in adapter["checks"]:
        verify(t)
        cmd = ([first] if argv[0] == "python3" else argv[:1]) + argv[1:]
        r = run_isolated(cmd, t, [], timeout)
        checks.append({"check": " ".join(argv), "exit": r["exit"], "problems": r["problems"],
                       "ok": r["exit"] == 0 and not r["problems"], "tail": r["output"][-1500:]})
    verify(t)
    return {"ok": all(x["ok"] for x in suites + checks), "suites": suites, "checks": checks}


def _suite_key(x):
    return x["suite"], x.get("discover"), x.get("python_path", x["python"])


def fewer_tests(base, cand):
    """Suites that ran fewer tests at the candidate than at the base (tests lost or hidden)."""
    ran = {_suite_key(x): x["ran"] for x in base["suites"]}
    return ["%s/%s on %s: %d < %d" % (x["suite"], x.get("discover"), x["python"], x["ran"], ran[_suite_key(x)])
            for x in cand["suites"] if x["ran"] < ran.get(_suite_key(x), 0)]


def _matches(pattern, root):
    """(id, path) pairs for a replay input glob. A pattern ending in '/' matches folders only."""
    dirs_only = pattern.endswith("/")
    pattern = pattern.rstrip("/")
    if pattern.startswith(("/", "~")):
        hits = [("abs:" + p, Path(p)) for p in sorted(glob.glob(os.path.expanduser(pattern)))]
    else:
        hits = [(str(p.relative_to(root)), p) for p in sorted(Path(root).glob(pattern))]
    return [(i, p) for i, p in hits if p.is_dir() or not dirs_only]


def _hash_input(p):
    links = [p] if p.is_symlink() else [x for x in p.rglob("*") if x.is_symlink()] if p.is_dir() else []
    if links:
        raise StageError("replay input %s contains a symlink" % links[0])
    return sha256_tree(p) if p.is_dir() else hashlib.sha256(p.read_bytes()).hexdigest()


def capture_input(folder):
    """An owner-chosen capture folder, taken literally (no glob)."""
    p = Path(os.path.expanduser(folder)).resolve()
    if not p.is_dir():
        raise StageError("capture input %s is not a folder" % p)
    return [("abs:" + str(p), p)]


def freeze_inputs(run_id, stage, base_tree, patterns=None, found=None):
    """One copy of the replay inputs, shared by base and candidate. Returns (folder, manifest);
    the manifest is ordered by input id, and copy n holds the n-th id."""
    if found is None:
        found = []
        for pat in patterns:
            hits = _matches(pat, base_tree)
            if not hits:
                raise StageError("replay input %r matched nothing" % pat)
            found += hits
    found = sorted(dict(found).items())  # one entry per id, in one canonical order
    manifest = {i: _hash_input(p) for i, p in found}
    dest = RUNS_DIR / run_id / "inputs" / stage / _digest(manifest)[:16]
    if not dest.is_dir():
        dest.parent.mkdir(parents=True, exist_ok=True)
        tmp = Path(tempfile.mkdtemp(dir=dest.parent))  # same filesystem, so the rename is atomic
        for n, (_, p) in enumerate(found):
            if p.is_dir():
                shutil.copytree(p, tmp / ("%03d" % n))
            else:
                shutil.copy2(p, tmp / ("%03d" % n))
        (tmp / "manifest.json").write_text(json.dumps(manifest, indent=1))
        tmp.rename(dest)
    for n, (i, _) in enumerate(found):  # the copy must still be what the manifest says
        if _hash_input(dest / ("%03d" % n)) != manifest[i]:
            raise StageError("frozen replay input %s changed" % i)
    return dest, manifest


def _outputs(out):
    files, keys, links = {}, {}, []
    for p in sorted(out.rglob("*")):
        if p.is_symlink():
            links.append(str(p.relative_to(out)))
        elif p.is_file():
            rel = str(p.relative_to(out))
            files[rel] = hashlib.sha256(p.read_bytes()).hexdigest()
            if p.suffix == ".json":
                try:
                    doc = json.loads(p.read_text(encoding="utf-8"))
                    if isinstance(doc, dict):
                        keys[rel] = {k: _digest(v) for k, v in doc.items()}
                except ValueError:
                    pass
    return files, keys, links


def replay_side(stage, t, inputs, manifest, python, timeout):
    res = {}
    for n, i in enumerate(manifest):
        verify(t)
        out = Path(tempfile.mkdtemp(prefix="shiv-replay-"))
        try:
            subst = {"{python}": python, "{input}": str(inputs / ("%03d" % n)), "{out}": str(out)}
            cmd = [x for x in stage["command"]]
            for tok, val in subst.items():
                cmd = [x.replace(tok, val) for x in cmd]
            r = run_isolated(cmd, t / stage["cwd"], [out], timeout, env=stage["env"], fork=False,
                             readable=[t, inputs])
            files, keys, links = _outputs(out)
        finally:
            shutil.rmtree(out, ignore_errors=True)
        missing = [e for e in stage["expect"] if not files.get(e) or files[e] == hashlib.sha256(b"").hexdigest()]
        res[i] = {"exit": r["exit"], "files": files, "json_keys": keys,
                  "problems": r["problems"] + ["missing or empty output %s" % m for m in missing]
                  + ["output symlink %s" % x for x in links]}
    return res


def _differ(a, b):
    """Keys whose values differ between two dicts (present in only one counts)."""
    return sorted(k for k in set(a) | set(b) if a.get(k) != b.get(k))


def replay(run_id, adapter, stage, sha, timeout=300, extra_input=None):
    """Replay the frozen inputs at the base and at sha and compare. extra_input: an owner-chosen
    capture folder replayed instead of the stage's inputs (reported, never a substitute gate)."""
    base_t = tree(run_id, adapter, adapter["base_sha"])
    cand_t = tree(run_id, adapter, sha)
    if extra_input:
        inputs, manifest = freeze_inputs(run_id, stage["name"] + "-capture", base_t,
                                         found=capture_input(extra_input))
    else:
        inputs, manifest = freeze_inputs(run_id, stage["name"], base_t, stage["inputs"])
    py = adapter["pythons"][0]
    key = _digest([adapter["base_sha"], adapter["sha256"], py["real"], py["version"], manifest, stage])
    cached = CACHE / (key + ".json")
    if cached.is_file():
        base = json.loads(cached.read_text())
    else:
        base = replay_side(stage, base_t, inputs, manifest, py["path"], timeout)
        if not any(r["exit"] or r["problems"] for r in base.values()):  # never cache a failure
            CACHE.mkdir(parents=True, exist_ok=True)
            tmp = cached.with_suffix(".tmp%d" % os.getpid())
            tmp.write_text(json.dumps(base))
            tmp.rename(cached)
    cand = base if sha == adapter["base_sha"] else replay_side(stage, cand_t, inputs, manifest, py["path"], timeout)
    failed, changed = {}, {}
    for i in manifest:
        b, c = base[i], cand[i]
        if b["exit"] or b["problems"] or c["exit"] or c["problems"]:
            failed[i] = {"base": [b["exit"]] + b["problems"], "candidate": [c["exit"]] + c["problems"]}
        elif b["files"] != c["files"]:
            changed[i] = {"files": _differ(b["files"], c["files"]),
                          "json_keys": {f: _differ(b["json_keys"].get(f, {}), c["json_keys"].get(f, {}))
                                        for f in _differ(b["json_keys"], c["json_keys"])}}
    fixtures = {}
    if not extra_input:  # how the candidate's own copy of the inputs differs from the frozen base copy
        cand_found = dict((i, p) for pat in stage["inputs"] if not pat.startswith(("/", "~"))
                          for i, p in _matches(pat, cand_t))
        now = {i: _hash_input(p) for i, p in cand_found.items()}
        rel = {i: d for i, d in manifest.items() if not i.startswith("abs:")}
        added = sorted(set(now) - set(rel))
        fixtures = {"added": added, "removed": sorted(set(rel) - set(now)),
                    "edited": sorted(i for i in set(now) & set(rel) if now[i] != rel[i])}
        if added:  # new inputs run at the candidate only: reported, and a failure fails the gate
            new_dir, new_manifest = freeze_inputs(run_id, stage["name"] + "-added", cand_t,
                                                  found=[(i, cand_found[i]) for i in added])
            for i, r in replay_side(stage, cand_t, new_dir, new_manifest, py["path"], timeout).items():
                if r["exit"] or r["problems"]:
                    failed[i] = {"base": ["not in base"], "candidate": [r["exit"]] + r["problems"]}
    verdict = "fail" if failed else ("changed" if changed else "pass")
    return {"verdict": verdict, "inputs": len(manifest), "input_manifest": _digest(manifest),
            "python": py["version"], "failed": failed, "changed": changed, "fixtures": fixtures}


def controlled_git(repo):
    """git with no global or system config, no hooks, and every filter driver the repository's own
    config defines replaced by a pass-through, so creating a worktree runs no project-defined code."""
    env = dict(os.environ, GIT_CONFIG_GLOBAL="/dev/null", GIT_CONFIG_NOSYSTEM="1")
    drivers = subprocess.run(["git", "-C", str(repo), "config", "--get-regexp", r"^filter\."], env=env,
                             capture_output=True, text=True).stdout.split("\n")
    args = ["git", "--no-replace-objects", "-C", str(repo), "-c", "core.hooksPath=/dev/null",
            "-c", "core.fsmonitor=false"]
    for name in sorted({ln.split()[0].rsplit(".", 1)[0] for ln in drivers if ln.strip()}):
        args += ["-c", name + ".smudge=cat", "-c", name + ".clean=cat", "-c", name + ".process=",
                 "-c", name + ".required=false"]
    return args, env


def make_worktree(adapter, branch, owner_task):
    """A new branch at the run's base SHA, checked out under the adapter's worktree_root."""
    if git(adapter["repo"], "check-ref-format", "--branch", branch).returncode or branch.startswith("-"):
        raise StageError("not a valid branch name: %r" % branch)
    path = Path(adapter["worktree_root"]) / branch.replace("/", "-")
    if path.exists():
        raise StageError("%s already exists" % path)
    args, env = controlled_git(adapter["repo"])
    # No checkout: the files are written straight from git objects (no filter, hook or attribute can
    # run, whatever branch-specific config says), then the index is read from the same tree.
    r = subprocess.run(args + ["worktree", "add", "--no-checkout", "-b", branch, str(path), adapter["base_sha"]],
                       env=env, capture_output=True, text=True)
    if r.returncode:
        raise StageError("git worktree add failed: %s" % r.stderr.strip())
    extract_tree(adapter["repo"], adapter["base_sha"], path)
    r = subprocess.run(["git", "--no-replace-objects", "-C", str(path), "read-tree", "HEAD"], env=env,
                       capture_output=True, text=True)
    if r.returncode:
        raise StageError("git read-tree failed: %s" % r.stderr.strip())
    return {"path": str(path), "branch": branch, "task": owner_task, "base_sha": adapter["base_sha"]}


def remove_worktree(adapter, path):
    """Remove a worktree Shiv created, only when it holds no uncommitted edits."""
    # status runs repository-configured helpers (fsmonitor, filters), so it runs isolated
    # The worktree's git metadata, validated against the owner repository's registered worktrees
    # before the sandbox may read it ("gitdir: <path>" may be relative to the worktree).
    if adapter is None:
        raise StageError("removing a worktree needs the run's adapter (the trusted repository)")
    dot_git = Path(path) / ".git"
    try:
        if dot_git.is_symlink():  # it could borrow another worktree's registration
            raise ValueError
        pointer = dot_git.read_text().strip()
        if not pointer.startswith("gitdir:"):
            raise ValueError
        gitdir = (Path(path) / pointer.split(":", 1)[1].strip()).resolve(strict=True)
        common = (gitdir / Path(gitdir, "commondir").read_text().strip()).resolve(strict=True)
    except (OSError, ValueError, RuntimeError):
        raise StageError("%s has no readable git worktree metadata; not removed" % path)
    # git's own back-pointer proves the metadata belongs to this worktree; the adapter, when given,
    # must own the repository
    try:
        back = Path(gitdir, "gitdir").read_text().strip()  # may be relative to the gitdir itself
        registered = (gitdir.parent == common / "worktrees"
                      and (gitdir / back).resolve(strict=True) == dot_git.resolve(strict=True))
    except (OSError, RuntimeError, ValueError):  # unreadable, looping or not text: not registered
        registered = False
    repo_git = Path(git(adapter["repo"], "rev-parse", "--path-format=absolute",
                        "--git-common-dir").stdout.strip()).resolve()
    if not registered or common != repo_git:
        raise StageError("%s is not a registered worktree of %s; not removed" % (path, adapter["repo"]))
    st = run_isolated(["git", "-c", "core.fsmonitor=false", "status", "--porcelain"], path, [], 120,
                      readable=[path, gitdir, common])
    if st["exit"] != 0 or st["problems"]:
        raise StageError("could not read the status of %s; not removed" % path)
    if st["output"].strip():
        raise StageError("%s has uncommitted edits; not removed" % path)
    args, env = controlled_git(adapter["repo"])
    r = subprocess.run(args + ["worktree", "remove", str(path)], env=env, capture_output=True, text=True)
    if r.returncode:
        raise StageError("git worktree remove failed: %s" % r.stderr.strip())


def live_draft(run_id, adapter, stage, sha, evidence):
    """A draft for the owner. Shiv never runs a live action."""
    d = Path(adapter["records"]) / "runs" / run_id / "live"
    d.mkdir(parents=True, exist_ok=True)
    path = d / ("%s-%s.md" % (stage["name"], sha[:12]))
    lines = ["# Live run draft: %s (%s)" % (stage["name"], adapter["name"]), "",
             "Shiv never runs this. The owner approves and runs each action.", "",
             "- candidate: %s" % sha, "- base: %s" % adapter["base_sha"],
             "- adapter: %s (sha256 %s)" % (adapter["file"], adapter["sha256"]),
             "- runbook: %s" % stage["runbook"], ""]
    lines += ["- evidence: %s %s for %s" % (k, v.get("verdict"), (v.get("candidate") or "")[:12])
              for k, v in sorted(evidence.items())]
    lines += ["", "Actionable: no. Fill in and verify each item from the runbook first:",
              "- [ ] exact command", "- [ ] target and bench mapping", "- [ ] time and cost budgets",
              "- [ ] capture and stop criteria", "- [ ] expected output files",
              "- [ ] how the output becomes a replay input"]
    path.write_text("\n".join(lines) + "\n")
    return path


def integrate_check(store, run_id, adapter, candidate, scope):
    """Before integration: same adapter file, required stage gates for this candidate, and a diff
    from the base that stays inside scope, avoids protected paths and adds no links."""
    if sha256_file(adapter["file"]) != adapter["sha256"]:  # the bytes; the pinned base SHA stays in force
        raise StageError("the adapter file changed since the run was created")
    gates = store.gates(run_id)
    accepted = [e["data"] for e in store.events(run_id, "replay_accepted")]
    for st in adapter["stages"]:
        if st["kind"] == "live":
            continue
        g = gates.get("adapter:" + st["name"])
        if not g or g["candidate"] != candidate:
            raise StageError("no %s gate for candidate %s" % (st["name"], candidate[:12]))
        ev = json.loads(g["evidence"])
        if ev.get("base_sha") != adapter["base_sha"] or ev.get("adapter_sha256") != adapter["sha256"]:
            raise StageError("%s gate was recorded under another base or adapter" % st["name"])
        if st["kind"] == "replay" and g["verdict"] == "changed":
            ok = any(a["stage"] == st["name"] and a["candidate"] == candidate
                     and sorted(a["inputs"]) == sorted(ev["changed"]) and a["evidence"] == _digest(ev)
                     for a in accepted)
            if not ok:
                raise StageError("%s changed outputs for %s without a matching replay-accept"
                                 % (st["name"], ", ".join(sorted(ev["changed"]))))
        elif g["verdict"] != "pass":
            raise StageError("%s gate is %s" % (st["name"], g["verdict"]))
    raw = git(adapter["repo"], "diff", "--raw", "--no-renames", "--ignore-submodules=none", "-z",
              adapter["base_sha"], candidate, "--", text=False)
    if raw.returncode:
        raise StageError("git diff failed: %s" % raw.stderr.decode(errors="replace").strip())
    fields = raw.stdout.split(b"\0")
    bad = []
    for meta, raw_path in zip(fields[0::2], fields[1::2]):
        if not meta:
            continue
        path = os.fsdecode(raw_path)
        new_mode = meta.decode().split()[1]
        if new_mode in ("120000", "160000"):
            bad.append("%s adds a %s" % (path, "symlink" if new_mode == "120000" else "submodule"))
        elif not in_scope(path, scope) or not in_scope(path, adapter["write_scope"]):
            bad.append("%s is outside the task scope" % path)
        elif in_scope(path, adapter["protected"]):
            bad.append("%s is protected" % path)
    if bad:
        raise StageError("candidate diff refused: " + "; ".join(bad))
