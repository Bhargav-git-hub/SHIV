"""Keep the publish copy of OpenShiv in step with this Mac's copy.

This Mac's repo carries the work history. The publish copy, a bare clone of the owner's personal
GitHub repo (git data only, no checkout: it exists to be pushed), carries the same framework under
the owner's personal identity. `sync` takes this repo's current commit, checks every path, every
byte, the message and the identity with the repo guard, and only then writes objects, builds the
tree, commits and moves the branch, only if its tip is still the one read. The publish copy's own
LICENSE is kept. It never pushes: the owner pushes, every other week.
Limits: someone who can edit the owner's git configuration can make git run programs; this module
turns hooks off but does not defend against that. If another process makes the publish branch
symbolic after the final check and its referent still points to the expected commit, sync can
replace the symbolic ref with a direct ref and record success; the referent stays unchanged.

Local only (never in either repo), in $SHIV_HOME/publish/:
  config.json  {"target", "remote", "branch", "name", "email"}: the approved bare clone, its branch
               and the personal identity
  state.json   the last synced source commit and the publish commit it became
Usage:
  python3 -m shiv.publish sync [--quiet]     exit 0 synced or nothing to do, 2 refused (copy
                                             unchanged), 1 failed
  python3 -m shiv.publish status
The post-commit hook (installed by shiv.setup) runs `sync --quiet`; without a config it does nothing.
"""
from __future__ import annotations

import argparse
import fcntl
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from shiv.telemetry.collect import REPO_ROOT, SHIV_HOME

KEEP = ("LICENSE",)  # the publish copy's own files, kept over anything with the same path
ATTRIBUTION = "Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
# Git passes its own variables to hooks (author, committer, index, repo); none may reach these calls.
CLEAN_ENV = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}


class Refused(Exception):
    """The sync stopped before writing anything to the publish copy."""


def home():
    return Path(os.environ.get("SHIV_HOME", SHIV_HOME)) / "publish"


# On the publish copy no hook runs and no line-ending conversion applies; reading this repo ignores
# replacement refs, so a pinned commit means its own bytes.
SAFE = ["-c", "core.hooksPath=/dev/null", "-c", "core.autocrlf=false", "-c", "commit.gpgSign=false",
        "--no-replace-objects"]


def git(cwd, *args, data=None, env=None):
    r = subprocess.run(["git"] + SAFE + ["-C", str(cwd)] + list(args), input=data, capture_output=True,
                       env=dict(CLEAN_ENV, **(env or {})))
    if r.returncode:
        raise RuntimeError("git %s: %s" % (" ".join(args[:2]), r.stderr.decode(errors="replace").strip()))
    return r.stdout


def ok(cwd, *args):
    return subprocess.run(["git"] + SAFE + ["-C", str(cwd)] + list(args), capture_output=True,
                          env=CLEAN_ENV).returncode == 0


def guard():
    """This repo's guard (scripts/check_clean.py), loaded as a module."""
    spec = importlib.util.spec_from_file_location("check_clean", REPO_ROOT / "scripts" / "check_clean.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def load(name):
    try:
        return json.loads((home() / name).read_text())
    except (OSError, ValueError):
        return None


def source_files(source, commit):
    """[(mode, path, bytes)] of a commit, read from the object store (no checkout, no export rules)."""
    entries = []
    for rec in git(source, "ls-tree", "-r", "-z", "--full-tree", commit).split(b"\0"):
        if not rec:
            continue
        meta, path = rec.split(b"\t", 1)
        mode, kind, oid = meta.decode().split()
        if kind != "blob":
            raise Refused("%s is a %s; only files can be published" % (path.decode(errors="replace"), kind))
        if os.path.basename(path) == b".gitattributes":  # attributes could make filters change bytes
            raise Refused("%s: attribute files are not published" % path.decode(errors="replace"))
        entries.append((mode, path.decode("utf-8", "surrogateescape"), oid))
    batch = subprocess.run(["git"] + SAFE + ["-C", str(source), "cat-file", "--batch"], capture_output=True, env=CLEAN_ENV,
                           input="".join(oid + "\n" for _, _, oid in entries).encode(), check=True).stdout
    out, pos = [], 0
    for mode, path, oid in entries:
        header_end = batch.index(b"\n", pos)
        size = int(batch[pos:header_end].split()[2])
        start = header_end + 1
        out.append((mode, path, batch[start:start + size]))
        pos = start + size + 1
    return out


def check_target(cfg, source):
    target = Path(cfg["target"]).expanduser()
    if not target.is_dir() or not ok(target, "rev-parse", "--git-dir"):
        raise Refused("no publish copy at %s" % target)
    if git(target, "rev-parse", "--is-bare-repository").decode().strip() != "true":
        raise Refused("the publish copy must be a bare clone (no checkout to overwrite)")
    common = lambda d: os.path.realpath(os.path.join(d, git(d, "rev-parse", "--git-common-dir").decode().strip()))  # noqa: E731
    if common(target) != os.path.realpath(target):
        raise Refused("git does not resolve the publish copy to %s" % target)
    if common(target) == common(source):
        raise Refused("the publish copy shares this repo's git directory")
    if git(target, "remote", "get-url", "origin").decode().strip() != cfg["remote"]:
        raise Refused("the publish copy's origin is not %s" % cfg["remote"])
    return target


def sync(quiet=False, source=REPO_ROOT):
    """One sync at a time (a lock in $SHIV_HOME/publish), so checkpoints never go backwards."""
    if not load("config.json"):
        if quiet:
            return 0
        raise Refused("no %s (target, remote, name, email)" % (home() / "config.json"))
    with open(home() / ".lock", "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        return _sync(quiet, source)


def _sync(quiet, source):
    cfg = load("config.json")
    if not cfg:
        if quiet:
            return 0
        raise Refused("no %s (target, remote, name, email)" % (home() / "config.json"))
    target = check_target(cfg, source)
    head = git(source, "rev-parse", "HEAD").decode().strip()      # pinned for the whole run
    ref = "refs/heads/" + cfg.get("branch", "main")
    if ok(target, "symbolic-ref", "-q", ref):
        raise Refused("%s in the publish copy is a symbolic ref; only a plain branch is published" % ref)
    old = git(target, "rev-parse", "--verify", ref).decode().strip()
    state = load("state.json") or {}
    if state.get("source") == head and state.get("dest") == old:
        return say(quiet, "in sync with %s" % head[:12])

    # Everything is checked before anything is written to the publish copy.
    mod = guard()
    terms = mod.denylist()
    files = [f for f in source_files(source, head) if f[1] not in KEEP]
    since = state.get("source")
    count = int(git(source, "rev-list", "--count", "%s..%s" % (since, head)).decode()) \
        if since and ok(source, "merge-base", "--is-ancestor", since, head) else None
    msg = ("OpenShiv update" + (": %d change%s from this Mac" % (count, "" if count == 1 else "s") if count else "")
           + "\n\n" + ATTRIBUTION + "\n")
    problems = [p for p in (mod.check(path, data, terms) for _, path, data in files) if p]
    for label, text in (("message", msg), ("name", cfg["name"]), ("email", cfg["email"])):
        if mod.check(label, text.encode(), terms):
            problems.append("%s: contains a denylisted term" % label)
    if problems:
        raise Refused("nothing written:\n" + "\n".join("  - " + p for p in problems))

    # Build the tree in a temporary index: the source files plus the copy's own LICENSE.
    keep = [rec for rec in git(target, "ls-tree", "-z", old, "--", *KEEP).split(b"\0") if rec]
    lines = []
    for mode, path, data in files:
        oid = git(target, "hash-object", "-w", "--no-filters", "--stdin", data=data).decode().strip()
        lines.append(("%s blob %s\t%s" % (mode, oid, path)).encode("utf-8", "surrogateescape"))
    fd, index = tempfile.mkstemp(prefix="shiv-publish-index-", dir=str(target))
    os.close(fd)
    os.unlink(index)
    try:
        env = {"GIT_INDEX_FILE": index}
        git(target, "update-index", "-z", "--index-info", data=b"\0".join(lines + keep) + b"\0", env=env)
        tree = git(target, "write-tree", env=env).decode().strip()
    finally:
        if os.path.exists(index):
            os.unlink(index)
    entry = lambda r: (r.split(b" ")[0].decode(), r.split(b" ")[2].split(b"\t")[0].decode(),  # noqa: E731
                       r.split(b"\t", 1)[1].decode("utf-8", "surrogateescape"))
    want = sorted([entry(line) for line in lines] + [entry(r) for r in keep])   # modes, blob ids, paths
    got = sorted(entry(r) for r in git(target, "ls-tree", "-r", "-z", tree).split(b"\0") if r)
    if got != want:
        raise RuntimeError("the built tree does not match the source commit; nothing published")
    if tree == git(target, "rev-parse", old + "^{tree}").decode().strip():
        if git(target, "rev-parse", "--verify", ref).decode().strip() != old:
            raise RuntimeError("the publish copy moved during the sync; nothing recorded")
        save(head, old)
        return say(quiet, "no file changes since the last sync (%s)" % head[:12])

    who = {"GIT_AUTHOR_NAME": cfg["name"], "GIT_AUTHOR_EMAIL": cfg["email"],
           "GIT_COMMITTER_NAME": cfg["name"], "GIT_COMMITTER_EMAIL": cfg["email"]}
    new = git(target, "commit-tree", "--no-gpg-sign", tree, "-p", old, data=msg.encode(), env=who).decode().strip()
    header = git(target, "cat-file", "commit", new).decode().split("\n\n", 1)[0]
    for role in ("author", "committer"):
        line = next(l for l in header.splitlines() if l.startswith(role + " "))
        if not line.startswith("%s %s <%s> " % (role, cfg["name"], cfg["email"])):
            raise RuntimeError("the commit's %s is not the approved identity; nothing published" % role)
    # The branch itself moves (never a ref it might point to), and only if its tip is still the one
    # read; the reflog entry, if any, carries the approved identity too.
    if ok(target, "symbolic-ref", "-q", ref):
        raise RuntimeError("%s became a symbolic ref during the sync; nothing published" % ref)
    git(target, "update-ref", "--no-deref", "-m", "OpenShiv update", ref, new, old, env=who)
    save(head, new)
    return say(quiet, "synced %s into %s as %s" % (head[:12], target, new[:12]))


def save(source, dest):
    p = home() / "state.json"
    tmp = p.with_name(p.name + ".tmp")
    tmp.write_text(json.dumps({"source": source, "dest": dest, "at": time.strftime("%Y-%m-%dT%H:%M:%S%z")},
                              indent=1) + "\n")
    os.replace(tmp, p)  # never a partial checkpoint


def say(quiet, text):
    if not quiet:
        print(text)
    return 0


def status(source=REPO_ROOT):
    """What waits: commits of this repo not yet synced, and publish commits not yet pushed."""
    cfg = load("config.json")
    if not cfg or not Path(cfg["target"]).expanduser().is_dir():
        return {"publish_copy": None}
    target = Path(cfg["target"]).expanduser()
    state = load("state.json") or {}
    ref = "refs/heads/" + cfg.get("branch", "main")
    head, dest = git(source, "rev-parse", "HEAD").decode().strip(), git(target, "rev-parse", ref).decode().strip()
    since = state.get("source")
    unsynced = int(git(source, "rev-list", "--count", "%s..%s" % (since, head)).decode()) \
        if since and ok(source, "merge-base", "--is-ancestor", since, head) else None
    up = subprocess.run(["git"] + SAFE + ["-C", str(target), "rev-list", "--count",
                         "refs/remotes/origin/%s..%s" % (cfg.get("branch", "main"), ref)],
                        capture_output=True, text=True, env=CLEAN_ENV)
    return {"publish_copy": str(target), "last_synced_source": since, "unsynced_commits": unsynced,
            "copy_changed_since_sync": state.get("dest") not in (None, dest),
            "not_pushed": int(up.stdout) if up.returncode == 0 else None}


def main(argv=None):
    ap = argparse.ArgumentParser(prog="shiv.publish")
    ap.add_argument("cmd", choices=["sync", "status"])
    ap.add_argument("--quiet", action="store_true")
    a = ap.parse_args(argv)
    if a.cmd == "status":
        print(json.dumps(status(), indent=1))
        return 0
    try:
        return sync(quiet=a.quiet)
    except Refused as exc:
        print("OpenShiv publish: refused, the publish copy is unchanged: %s" % exc, file=sys.stderr)
        return 2
    except (RuntimeError, OSError, subprocess.CalledProcessError) as exc:
        print("OpenShiv publish: failed: %s (check: python3 -m shiv.publish status)" % exc, file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
