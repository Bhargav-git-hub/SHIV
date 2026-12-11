"""OpenShiv role definitions: install and status (docs/TUNING.md). Promotion is not enabled yet.

  python3 -m shiv.tune status     each definition: version tag, sha256, installed link
  python3 -m shiv.tune install    link each definition into the runtime's agent folder

The definitions live in this repo under roles/. For Claude Code the agent folder is
~/.claude/agents (override with SHIV_AGENT_DIR); another runtime needs its own install step.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
from pathlib import Path

from shiv.evals import definition_tag
from shiv.telemetry.collect import REPO_ROOT

DEFINITIONS = REPO_ROOT / "roles"


def agent_dir():
    return Path(os.environ.get("SHIV_AGENT_DIR", "~/.claude/agents")).expanduser()


def status():
    rows = []
    for f in sorted(DEFINITIONS.glob("*.md")):
        link = agent_dir() / f.name
        installed = link.is_symlink() and link.resolve() == f.resolve()
        rows.append({"name": f.stem, "tag": definition_tag(f), "sha256": hashlib.sha256(f.read_bytes()).hexdigest(),
                     "installed": installed, "link": str(link)})
    return rows


def install():
    """Link every definition. Never replaces a file or a link that points somewhere else."""
    out = []
    agent_dir().mkdir(parents=True, exist_ok=True)
    for f in sorted(DEFINITIONS.glob("*.md")):
        if not definition_tag(f):
            raise SystemExit("%s has no 'Definition version:' line" % f.name)
        link = agent_dir() / f.name
        if link.is_symlink() and link.resolve() == f.resolve():
            out.append({"name": f.stem, "action": "already linked"})
            continue
        if link.exists() or link.is_symlink():
            raise SystemExit("%s exists and is not a link to %s; not replacing it" % (link, f))
        link.symlink_to(f)
        out.append({"name": f.stem, "action": "linked", "link": str(link)})
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(prog="shiv.tune")
    ap.add_argument("cmd", choices=["status", "install"])
    a = ap.parse_args(argv)
    print(json.dumps(status() if a.cmd == "status" else install(), indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
