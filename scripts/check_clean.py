#!/usr/bin/env python3
"""Pre-commit guard: keep project material and runtime data out of the OpenShiv repo.

Blocks a commit when a staged file
  - is runtime data (*.db, *.sqlite, *.jsonl, *.log) or sits under data/, runs/, projects/, or
  - contains a term from the local denylist ($SHIV_HOME/denylist.txt, one term per line, case
    insensitive, whole words; '#' starts a comment). The denylist stays outside the repo, so the terms it
    protects are never committed either.

Install once (both hooks; pre-push re-checks every tracked file before anything leaves the Mac):
  ln -sf ../../scripts/check_clean.py .git/hooks/pre-commit
  printf '#!/bin/sh\nexec python3 scripts/check_clean.py --all\n' > .git/hooks/pre-push && chmod +x .git/hooks/pre-push
Hooks are a convenience on this machine; the pre-push check is the publication boundary.
Run by hand:   python3 scripts/check_clean.py [--all | --history REF]   (REF: every reachable file version)
"""
from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path

BLOCKED_SUFFIXES = {".db", ".sqlite", ".sqlite3", ".jsonl", ".log", ".db-wal", ".db-shm",
                    ".db-journal", ".sqlite-wal", ".sqlite-shm", ".sqlite-journal"}
BLOCKED_DIRS = {"data", "runs", "projects"}


def denylist():
    home = Path(os.environ.get("SHIV_HOME", Path.home() / ".shiv"))
    path = home / "denylist.txt"
    if not path.exists():
        return []
    terms = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.split("#", 1)[0].strip()
        if line:
            terms.append(line.lower())
    return terms


def files(all_files):
    cmd = (["git", "ls-files", "-z"] if all_files else
           ["git", "diff", "--cached", "--name-only", "-z", "--diff-filter=ACMRT"])
    out = subprocess.run(cmd, capture_output=True, check=True).stdout
    return [f.decode("utf-8", "surrogateescape") for f in out.split(b"\0") if f]


def content(path, all_files):
    if all_files:
        return Path(path).read_bytes()
    return subprocess.run(["git", "show", ":" + path], capture_output=True, check=True).stdout


def check(path, data, terms):
    """The problem with one file (path and bytes), or None."""
    p = Path(path)
    name = p.name.lower()
    if (any(name.endswith(suf) for suf in BLOCKED_SUFFIXES) or (set(p.parts[:-1]) & BLOCKED_DIRS)
            or name.startswith(".env") or name in ("monitor.token", "denylist.txt")):
        return "%s: runtime data or project folder" % path
    text = (path + "\n" + data.decode("utf-8", errors="ignore")).lower()
    hits = sorted({t for t in terms if re.search(r"(?<![a-z0-9])%s(?![a-z0-9])" % re.escape(t), text)})
    return "%s: contains %d denylisted term(s)" % (path, len(hits)) if hits else None


def problems(all_files=False):
    terms = denylist()
    found = [check(path, content(path, all_files), terms) for path in files(all_files)]
    return [f for f in found if f]


def history(ref, names=()):
    """Problems in everything a bundle of ref would carry: every path of every commit (one content
    check per blob), every commit message, and the ref names it will be published under."""
    terms = denylist()
    git = lambda *a: subprocess.run(["git"] + list(a), capture_output=True, check=True).stdout
    found, verdicts = [], {}
    for name in (ref,) + tuple(names):
        if check(name, b"", terms):
            found.append("ref %s: contains a denylisted term" % name)
    for commit in git("rev-list", ref).decode().split():
        msg = git("log", "-1", "--format=%B", commit)
        if check("commit-message", msg, terms):
            found.append("commit %s message: contains a denylisted term" % commit[:12])
        for rec in git("ls-tree", "-r", "-z", "--full-tree", commit).split(b"\0"):
            if not rec:
                continue
            meta, path = rec.split(b"\t", 1)
            oid, path = meta.split()[2].decode(), path.decode("utf-8", "surrogateescape")
            key = (path, oid)
            if key in verdicts:
                continue
            data = git("cat-file", "blob", oid) if meta.split()[1] == b"blob" else b""
            verdicts[key] = check(path, data, terms)
            if verdicts[key]:
                found.append("%s (commit %s)" % (verdicts[key], commit[:12]))
    return found


def main(argv):
    names = [argv[i + 1] for i, a in enumerate(argv) if a == "--ref" and i + 1 < len(argv)]
    found = history(argv[argv.index("--history") + 1], names) if "--history" in argv else problems("--all" in argv)
    if found:
        sys.stderr.write("OpenShiv guard: commit blocked; keep these out of the framework repo:\n")
        sys.stderr.write("".join("  - %s\n" % f for f in found))
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
