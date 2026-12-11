"""Live view in VS Code: one workspace per run with every task worktree and the run's records.

  python3 -m shiv.vscode open --run R [--profile NAME] [--no-open]

The workspace file goes to the adapter's records/runs/<run>/. It turns off automatic tasks, git
autofetch and extension recommendations. It opens in the VS Code profile "Shiv review" (created
empty by VS Code on first use: no extensions, no settings sync) unless another profile is named.
VS Code then shows edits as agents make them. Its git integration is off in this workspace, since
git would run repository-configured helpers and filters outside the sandbox; diffs come from the
runner. Do not trust the workspace when VS Code asks: Restricted Mode keeps a worktree's own
settings, tasks and extension code from running. Builds and tests stay with the runner.
"""
from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
from pathlib import Path

from shiv.runner.store import Store

PROFILE = "Shiv review"
VSCODE_APP = "/Applications/Visual Studio Code.app/Contents/Resources/app/bin/code"
# git.enabled off: VS Code's git would run repository-configured helpers (which may resolve into the
# worktree) and filters the worktree's own attributes select. Edits still show live in the editor.
SETTINGS = {"task.allowAutomaticTasks": "off", "git.enabled": False, "git.autofetch": False,
            "extensions.ignoreRecommendations": True, "telemetry.telemetryLevel": "off"}


def code_cli():
    return shutil.which("code") or (VSCODE_APP if Path(VSCODE_APP).exists() else None)


def workspace(store, run_id):
    """Write the run's .code-workspace file; returns its path."""
    bound = store.events(run_id, "adapter_bound")
    if not bound:
        raise SystemExit("run %s has no adapter, so no project worktrees to show" % run_id)
    ad = bound[-1]["data"]
    live = {}  # events in order: the latest creation or removal of each path wins
    for e in store.events(run_id):
        if e["kind"] == "worktree_created":
            live[e["data"]["path"]] = e["data"]
        elif e["kind"] == "worktree_removed":
            live.pop(e["data"]["path"], None)
    folders = [{"name": "%s (%s)" % (Path(path).name, d["branch"]), "path": path} for path, d in live.items()]
    run_dir = Path(ad["records"]) / "runs" / run_id
    run_dir.mkdir(parents=True, exist_ok=True)
    folders.append({"name": "run records", "path": str(run_dir)})
    path = run_dir / ("%s.code-workspace" % run_id)
    path.write_text(json.dumps({"folders": folders, "settings": SETTINGS}, indent=1))
    return path


def open_run(run_id, profile=PROFILE, launch=True, store=None):
    path = workspace(store or Store(), run_id)
    cli = code_cli()
    if launch and cli:
        subprocess.Popen([cli, "--profile", profile, str(path)], stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, start_new_session=True)
        return {"workspace": str(path), "opened_with": cli, "profile": profile}
    return {"workspace": str(path), "opened_with": None,
            "note": "open it in VS Code (code --profile %r %s)" % (profile, path)}


def main(argv=None):
    ap = argparse.ArgumentParser(prog="shiv.vscode", allow_abbrev=False)
    ap.add_argument("cmd", choices=["open"])
    ap.add_argument("--run", required=True)
    ap.add_argument("--profile", default=PROFILE)
    ap.add_argument("--no-open", action="store_true")
    a = ap.parse_args(argv)
    print(json.dumps(open_run(a.run, a.profile, not a.no_open), indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
