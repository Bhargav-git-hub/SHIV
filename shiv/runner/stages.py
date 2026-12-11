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
import stat
import subprocess
import tempfile
import uuid
from pathlib import Path

from shiv.adapter import in_scope
from shiv.runner.procs import (disk_blob, extract_tree, run_isolated, run_unittest, same_name, sha256_file,
                               sha256_tree, spelled_as, tree_entries, write_paths)
from shiv.runner.store import RUNS_DIR
from shiv.telemetry.collect import SHIV_HOME

CACHE = SHIV_HOME / "cache" / "replay"


class StageError(Exception):
    pass


def _digest(obj):
    return hashlib.sha256(json.dumps(obj, sort_keys=True).encode()).hexdigest()


def git(repo, *args, text=True, env=None):
    return subprocess.run(["git", "--no-replace-objects", "-C", str(repo), "-c", "core.hooksPath=/dev/null"]
                          + list(args), capture_output=True, text=text, env=env)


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
    try:
        dirty = worktree_status(adapter, path).strip()
    except StageError as exc:
        raise StageError("%s; not removed" % exc)
    if dirty:
        raise StageError("%s has uncommitted edits; not removed" % path)
    args, env = controlled_git(adapter["repo"])
    r = subprocess.run(args + ["worktree", "remove", str(path)], env=env, capture_output=True, text=True)
    if r.returncode:
        raise StageError("git worktree remove failed: %s" % r.stderr.strip())


def worktree_status(adapter, path):
    """`git status --porcelain` of a registered worktree of the adapter's repository."""
    # status runs isolated, with repository-configured helpers (fsmonitor, filters, hooks) turned off
    # The worktree's git metadata, validated against the owner repository's registered worktrees
    # before the sandbox may read it ("gitdir: <path>" may be relative to the worktree).
    if adapter is None:
        raise StageError("reading a worktree's status needs the run's adapter (the trusted repository)")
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
        raise StageError("%s has no readable git worktree metadata" % path)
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
        raise StageError("%s is not a registered worktree of %s" % (path, adapter["repo"]))
    args, _ = controlled_git(path)  # filters replaced by cat, hooks and fsmonitor off: no project code
    st = run_isolated(args + ["-c", "submodule.recurse=false", "status", "--porcelain", "--ignore-submodules=all"],
                      path, [], 120, readable=[path, gitdir, common],
                      env={"GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_NOSYSTEM": "1", "GIT_NO_LAZY_FETCH": "1"})
    if st["exit"] != 0 or st["problems"]:
        raise StageError("could not read the status of %s" % path)
    return st["output"]


# Files a Codex patch never changes, at any depth and in any letter case: git attributes and
# submodules (they steer later checkouts), agent and tool approval config, and agent instructions
# (the owner approves those). A project's gate scripts and hooks belong in the adapter's "protected".
PATCH_REFUSED_NAMES = {".gitattributes", ".gitmodules", ".mcp.json", "agents.md", "agents.override.md",
                       "claude.md", "claude.local.md"}
PATCH_REFUSED_FOLDERS = {".git", ".claude", ".codex", ".githooks", ".husky"}


def _in_the_way(root, rel):
    """True when something already sits at rel, or a link or file sits where one of its folders
    goes (checked with lstat, folder by folder, so no link is followed)."""
    cur, parts = Path(root), rel.split("/")
    for i, name in enumerate(parts):
        cur = cur / name
        try:
            st = os.lstat(cur)
        except FileNotFoundError:
            return False
        if i < len(parts) - 1 and not stat.S_ISDIR(st.st_mode):
            return True
    return True


def _refused(path):
    parts = [same_name(x) for x in path.split("/")]
    return parts[-1] in PATCH_REFUSED_NAMES or bool(PATCH_REFUSED_FOLDERS.intersection(parts[:-1]))


def _promote(quarantine, objects):
    """Copy the quarantine's objects into the repository: each through a uniquely named temporary
    file that is removed if the copy fails. Another process publishing the same object is harmless."""
    for f in sorted(quarantine.rglob("*")):
        if f.is_file():
            dest = objects / f.relative_to(quarantine)
            if dest.exists():
                continue
            dest.parent.mkdir(exist_ok=True)
            part = dest.with_name("%s.shiv-%s" % (dest.name, uuid.uuid4().hex))
            try:
                shutil.copyfile(f, part)
                os.replace(part, dest)
            except OSError:
                try:
                    os.unlink(part)
                except OSError:
                    pass
                raise


class PatchFailed(StageError):
    """The patch passed every check and its objects joined the repository, then landing it failed."""


def apply_patch(adapter, path, branch, patch, scope, identity, message, journal, expect_base=None):
    """Commit a unified diff onto the branch of a run worktree. The git calls replace the
    repository's filter drivers with cat and turn hooks, fsmonitor and submodule recursion off;
    status checks also run sandboxed.

    The patch is applied to a scratch index with new objects in a quarantine folder, so a patch
    refused by the checks leaves nothing in the repository (StageError). Checks: check_diff and the
    name rules against the branch tip (expect_base, when given, must still be the tip); files it
    adds must not be shadowed by untracked or ignored ones; every tracked file it touches must still
    hold the tip's content on disk, whatever the index flags say. Then the objects join the
    repository and the branch moves only if it is still at the tip. From there a failure is
    PatchFailed: the changed paths are rewritten (no links followed, new inodes), and the worktree
    must be clean with every path spelled as in the commit; otherwise the branch, files and index
    are put back. A failed undo says so. `journal` (JSON) records base, commit, paths and the state
    (moving, not moved, done, undone, inconsistent); if the runner is killed it may still say
    "moving": the branch is then at base or commit, and the files match one of them or are mixed.
    Assumes nothing else writes the worktree meanwhile: the runner's lock fences only runner steps."""
    try:
        dirty = worktree_status(adapter, path).strip()
    except StageError as exc:
        raise StageError("%s; patch not applied" % exc)
    if dirty:
        raise StageError("%s has uncommitted edits; patch not applied" % path)
    args, env = controlled_git(path)

    def run(*a, extra=None, data=None):
        r = subprocess.run(args + list(a), env=dict(env, GIT_NO_LAZY_FETCH="1", **(extra or {})), input=data,
                           capture_output=True)
        if r.returncode:
            raise StageError("git %s failed: %s" % (a[0], r.stderr.decode(errors="replace").strip()))
        return r.stdout.decode().strip()
    ref = "refs/heads/" + branch
    if run("symbolic-ref", "HEAD") != ref:
        raise StageError("%s is not on branch %s" % (path, branch))
    head = run("rev-parse", "--verify", ref + "^{commit}")
    if expect_base and head != expect_base:
        raise StageError("the branch moved from %s to %s while Codex worked; patch not applied"
                         % (expect_base[:12], head[:12]))
    try:
        old = {rel: (mode, oid) for mode, oid, rel in tree_entries(path, head)}  # the undo restores these
    except ValueError as exc:
        raise StageError("the branch tip cannot be restored by the runner (%s); patch not applied" % exc)
    objects = Path(run("rev-parse", "--path-format=absolute", "--git-common-dir")) / "objects"
    with tempfile.TemporaryDirectory(prefix="shiv-patch-") as tmp:
        quarantine = Path(tmp) / "objects"
        quarantine.mkdir()
        q = {"GIT_OBJECT_DIRECTORY": str(quarantine), "GIT_ALTERNATE_OBJECT_DIRECTORIES": str(objects)}
        scratch = dict(q, GIT_INDEX_FILE=str(Path(tmp) / "index"))
        (Path(tmp) / "change.patch").write_bytes(patch.encode())
        run("read-tree", head, extra=scratch)
        try:
            run("apply", "--cached", "--whitespace=nowarn", str(Path(tmp) / "change.patch"), extra=scratch)
        except StageError as exc:
            raise StageError("the patch does not apply: %s" % exc)
        tree = run("write-tree", extra=scratch)
        if tree == run("rev-parse", head + "^{tree}"):
            raise StageError("the patch changes nothing")
        paths = check_diff(adapter, head, tree, scope, "patch", env=dict(os.environ, **q))
        refused = [p for p in paths if _refused(p)]
        if refused:
            raise StageError("patch refused: %s %s instructions, approval or git config"
                             % (", ".join(refused), "is" if len(refused) == 1 else "are"))
        try:
            new = {rel for _, _, rel in tree_entries(path, tree, q)}  # files only, safe names, no case clashes
        except ValueError as exc:
            raise StageError("patch refused: %s" % exc)
        gone = {same_name(p) for p in paths if p in old}
        shadowed = [p for p in paths if p not in old and same_name(p) not in gone and _in_the_way(path, p)]
        if shadowed:
            raise StageError("patch refused: untracked or ignored files are in the way: %s" % ", ".join(shadowed))
        fmt = run("rev-parse", "--show-object-format")
        changed = [p for p in paths if p in old and disk_blob(path, p, fmt) != old[p]]
        if changed:
            raise StageError("patch refused: changed on disk although git reports no edit: %s" % ", ".join(changed))
        who = {"GIT_AUTHOR_NAME": identity[0], "GIT_AUTHOR_EMAIL": identity[1],
               "GIT_COMMITTER_NAME": identity[0], "GIT_COMMITTER_EMAIL": identity[1]}
        commit = run("commit-tree", "--no-gpg-sign", tree, "-p", head, extra=dict(q, **who), data=message.encode())
        try:
            _promote(quarantine, objects)  # the checked objects join the repository
            promoted = None
        except OSError as exc:
            promoted = exc

    def note(state, **more):  # replaced whole, so an interrupted update keeps the last record
        part = Path("%s.%s" % (journal, uuid.uuid4().hex))
        try:
            part.write_text(json.dumps(dict({"worktree": str(path), "branch": branch, "base": head, "commit": commit,
                                             "paths": paths, "state": state}, **more), indent=1))
            os.replace(part, journal)
        except OSError:
            try:
                part.unlink()
            except OSError:
                pass
            raise
    if promoted is not None:
        try:
            note("not moved", error=str(promoted), objects="some may have joined the repository")
        except OSError:
            pass
        raise PatchFailed("the patch's objects could not all join the repository (%s); some may have; "
                          "the branch and files were not changed" % promoted)
    try:
        note("moving")
        run("update-ref", "-m", "OpenShiv: Codex patch", ref, commit, head)
    except (OSError, StageError) as exc:
        try:
            note("not moved", error=str(exc))
        except OSError:
            pass
        raise PatchFailed("the patch did not land (%s); the branch and files were not changed" % exc)
    try:
        write_paths(path, commit, path, paths)
        run("read-tree", commit)
        if worktree_status(adapter, path).strip():
            raise StageError("the worktree does not match the patch commit after writing")
        misspelled = [p for p in paths if p in new and not spelled_as(path, p)]
        if misspelled:
            raise StageError("on disk these are not spelled as in the commit: %s" % ", ".join(misspelled))
    except Exception as exc:
        undo = []
        for step in (lambda: run("update-ref", "-m", "OpenShiv: Codex patch undone", ref, head, commit),
                     lambda: write_paths(path, head, path, paths), lambda: run("read-tree", head)):
            try:
                step()
            except Exception as err:  # keep going: each step undoes a separate part
                undo.append(str(err))
        try:
            note("undone" if not undo else "inconsistent", error=str(exc), undo_errors=undo)
            unrecorded = ""
        except OSError as err:
            unrecorded = "; the journal could not be written (%s)" % err
        if undo:
            raise PatchFailed("patch failed (%s) and the undo did not finish (%s); see %s%s"
                              % (exc, "; ".join(undo), journal, unrecorded))
        raise PatchFailed("patch failed and was undone: %s%s" % (exc, unrecorded))
    done = {"commit": commit, "base": head, "paths": paths}
    try:
        note("done")
    except OSError as exc:  # the patch landed; only its journal is missing
        done["journal_error"] = str(exc)
    return done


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
    check_diff(adapter, adapter["base_sha"], candidate, scope, "candidate diff")


def _within(path, prefixes):
    """in_scope, comparing names the way a macOS volume does (case and Unicode form ignored)."""
    return in_scope(same_name(path), [same_name(p) for p in prefixes])


def check_diff(adapter, base, target, scope, what, env=None):
    """The paths a diff from base to target (commits or trees) changes. Refused when one leaves the
    task scope or the adapter's write scope, is protected, or is a link or submodule."""
    raw = git(adapter["repo"], "diff", "--raw", "--no-renames", "--ignore-submodules=none", "-z",
              base, target, "--", text=False, env=env)
    if raw.returncode:
        raise StageError("git diff failed: %s" % raw.stderr.decode(errors="replace").strip())
    fields = raw.stdout.split(b"\0")
    bad, paths = [], []
    for meta, raw_path in zip(fields[0::2], fields[1::2]):
        if not meta:
            continue
        path = os.fsdecode(raw_path)
        paths.append(path)
        new_mode = meta.decode().split()[1]
        if new_mode in ("120000", "160000"):
            bad.append("%s adds a %s" % (path, "symlink" if new_mode == "120000" else "submodule"))
        elif not _within(path, scope) or not _within(path, adapter["write_scope"]):
            bad.append("%s is outside the task scope" % path)
        elif _within(path, adapter["protected"]):
            bad.append("%s is protected" % path)
    if bad:
        raise StageError("%s refused: %s" % (what, "; ".join(bad)))
    return paths
