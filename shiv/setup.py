"""Set up OpenShiv on this machine, report what is in place, or export the repo for transfer.

  python3 -m shiv.setup            set up (idempotent; never overwrites without saying so)
  python3 -m shiv.setup --check    report only; change nothing
  python3 -m shiv.setup export --out FILE [--branch main]
                                   check every file version on the branch, then write a git bundle
                                   of that branch only (the one artifact to move to another machine)

Guide: docs/SETUP.md.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

from shiv.telemetry.collect import REPO_ROOT, SHIV_HOME

CONFIG_TEMPLATE = {
    "sources": {},
    "knowledge": [],
    "engines": {},
    "roles": {"validator": {"engine": "claude"}},
}
OLD_PRE_PUSH = "#!/bin/sh\nexec python3 scripts/check_clean.py --all\n"
_LOOP = ("while read local_ref local_sha remote_ref remote_sha; do\n"
         "  case \"$local_sha\" in 0000000000000000000000000000000000000000) continue;; esac\n")
_HISTORY = "  python3 scripts/check_clean.py --history \"$local_sha\" || exit 1\ndone\nexit 0\n"
_WITH_REFS = ("  python3 scripts/check_clean.py --history \"$local_sha\" --ref \"$local_ref\" --ref \"$remote_ref\" || exit 1\n"
              "done\nexit 0\n")
_HEAD = "#!/bin/sh\n# %s: check the history of every commit being pushed\n"
PRE_PUSH = _HEAD % "OpenShiv" + _LOOP + _WITH_REFS
# Hooks earlier versions installed, recognised exactly so setup can upgrade them ("Agent Shiv" is
# the project's former name).
OLDER_SHIV_HOOKS = (OLD_PRE_PUSH, _HEAD % "Agent Shiv" + _LOOP + _HISTORY, _HEAD % "OpenShiv" + _LOOP + _HISTORY,
                    _HEAD % "Agent Shiv" + _LOOP + _WITH_REFS)
POST_COMMIT = ("#!/bin/sh\n# OpenShiv: mirror this commit into the publish copy (shiv.publish), if one is configured\n"
               "python3 -m shiv.publish sync --quiet\n"
               "case $? in 0) ;; 2) echo \"OpenShiv: publish sync refused; the publish copy is unchanged\" >&2 ;;\n"
               "  *) echo \"OpenShiv: publish sync failed; run python3 -m shiv.publish status\" >&2 ;; esac\n"
               "exit 0\n")
OLDER_POST_COMMIT = ("#!/bin/sh\n# OpenShiv: mirror this commit into the publish copy (shiv.publish), if one exists\n"
                     "python3 -m shiv.publish sync --quiet || echo \"OpenShiv: publish sync refused; see above\" >&2\n"
                     "exit 0\n",)
VSCODE_APP = "/Applications/Visual Studio Code.app/Contents/Resources/app/bin/code"


def _step(rows, name, status, detail=""):
    rows.append({"step": name, "status": status, "detail": detail})


def setup(check=False):
    rows = []
    ok = sys.version_info >= (3, 11)
    _step(rows, "python", "ok" if ok else "missing", "%d.%d (need 3.11+)" % sys.version_info[:2])
    _step(rows, "git", "ok" if shutil.which("git") else "missing")

    if SHIV_HOME.is_dir():
        _step(rows, "runtime folder", "ok", str(SHIV_HOME))
    elif check:
        _step(rows, "runtime folder", "missing", str(SHIV_HOME))
    else:
        SHIV_HOME.mkdir(mode=0o700, parents=True)
        _step(rows, "runtime folder", "created", str(SHIV_HOME))

    cfg = SHIV_HOME / "config.json"
    if cfg.exists():
        _step(rows, "config.json", "kept", "existing file left as it is")
    elif check:
        _step(rows, "config.json", "missing")
    else:
        cfg.write_text(json.dumps(CONFIG_TEMPLATE, indent=1))
        cfg.chmod(0o600)
        _step(rows, "config.json", "created", "template: no sources, no knowledge, default engines")

    deny = SHIV_HOME / "denylist.txt"
    if deny.exists():
        _step(rows, "denylist.txt", "kept")
    elif check:
        _step(rows, "denylist.txt", "missing", "add one term per line that must never be committed")
    else:
        deny.write_text("# one term per line that must never enter the repo (project, chip, host names)\n")
        deny.chmod(0o600)
        _step(rows, "denylist.txt", "created", "empty: add your own terms")

    hooks = REPO_ROOT / ".git" / "hooks"
    if hooks.is_dir():
        pre_commit, pre_push = hooks / "pre-commit", hooks / "pre-push"
        target = Path("../../scripts/check_clean.py")
        if pre_commit.is_symlink() and Path(os.readlink(pre_commit)) == target:
            _step(rows, "pre-commit hook", "ok")
        elif pre_commit.exists() or pre_commit.is_symlink():
            _step(rows, "pre-commit hook", "skipped", "another hook is installed; not replaced")
        elif check:
            _step(rows, "pre-commit hook", "missing")
        else:
            pre_commit.symlink_to(target)
            _step(rows, "pre-commit hook", "installed", "remove .git/hooks/pre-commit to undo")
        if pre_push.exists() and pre_push.read_text() == PRE_PUSH:
            _step(rows, "pre-push hook", "ok")
        elif pre_push.exists() and pre_push.read_text() in OLDER_SHIV_HOOKS and not check:
            pre_push.write_text(PRE_PUSH)
            _step(rows, "pre-push hook", "upgraded", "now checks the commits being pushed")
        elif pre_push.exists() and pre_push.read_text() in OLDER_SHIV_HOOKS:
            _step(rows, "pre-push hook", "outdated", "setup upgrades it")
        elif pre_push.exists():
            _step(rows, "pre-push hook", "skipped", "another hook is installed; not replaced")
        elif check:
            _step(rows, "pre-push hook", "missing")
        else:
            pre_push.write_text(PRE_PUSH)
            pre_push.chmod(0o755)
            _step(rows, "pre-push hook", "installed", "remove .git/hooks/pre-push to undo")
        post_commit = hooks / "post-commit"
        if post_commit.exists() and post_commit.read_text() == POST_COMMIT:
            _step(rows, "post-commit hook", "ok", "mirrors each commit into the publish copy")
        elif post_commit.exists() and post_commit.read_text() in OLDER_POST_COMMIT and not check:
            post_commit.write_text(POST_COMMIT)
            _step(rows, "post-commit hook", "upgraded", "reports a refusal and a failure apart")
        elif post_commit.exists():
            _step(rows, "post-commit hook", "skipped", "another hook is installed; not replaced")
        elif check:
            _step(rows, "post-commit hook", "missing")
        else:
            post_commit.write_text(POST_COMMIT)
            post_commit.chmod(0o755)
            _step(rows, "post-commit hook", "installed", "mirrors each commit into the publish copy, if one exists")

    if check:
        rec = SHIV_HOME / "isolation.json"
        _step(rows, "isolation", "recorded" if rec.exists() else "not yet qualified",
              "the self-test runs on first use or on `python3 -m shiv.setup`")
    else:
        from shiv.runner import procs
        try:
            passed = procs.qualified()
            _step(rows, "isolation", "ok" if passed else "FAILED", "backend %s; details in %s"
                  % (procs._backend(), SHIV_HOME / "isolation.json"))
        except Exception as exc:  # noqa: BLE001 - reported, setup goes on
            _step(rows, "isolation", "unavailable", str(exc))

    claude, codex = shutil.which("claude"), shutil.which("codex")
    _step(rows, "claude CLI", "found" if claude else "not found", claude or "Claude engine unavailable")
    _step(rows, "codex CLI", "found" if codex else "not found", codex or "Codex engine unavailable")
    if claude:
        from shiv import tune
        if check:
            missing = [r["name"] for r in tune.status() if not r["installed"]]
            _step(rows, "role definitions", "ok" if not missing else "not linked", ", ".join(missing))
        else:
            try:
                done = tune.install()
                _step(rows, "role definitions", "ok", ", ".join("%s: %s" % (r["name"], r["action"]) for r in done))
            except SystemExit as exc:
                _step(rows, "role definitions", "skipped", str(exc))
    code = shutil.which("code") or (VSCODE_APP if Path(VSCODE_APP).exists() else None)
    _step(rows, "VS Code CLI", "found" if code else "not found", code or "live view prints paths instead")
    _step(rows, "walls (optional)", "manual",
          "Claude Code on macOS: sudo SHIV_REPO=\"$PWD\" scripts/install_walls.sh (see docs/ORG.md); not run by setup")
    _step(rows, "desktop connector (optional)", "manual", "see shiv/mcp_server.py for the config entry")
    return rows


def export(out, branch="main"):
    """Check every file version reachable from branch, then bundle that branch alone."""
    out = Path(out).expanduser().resolve()
    if out == REPO_ROOT or REPO_ROOT in out.parents:
        raise SystemExit("write the bundle outside the repo")
    git = ["git", "-C", str(REPO_ROOT)]
    ref = "refs/heads/%s" % branch
    oid = subprocess.run(git + ["rev-parse", "--verify", "--quiet", ref + "^{commit}"], capture_output=True,
                         text=True).stdout.strip()
    if not oid:
        raise SystemExit("no branch %s" % branch)
    check = subprocess.run([sys.executable, "scripts/check_clean.py", "--history", oid, "--ref", ref], cwd=REPO_ROOT,
                           capture_output=True, text=True)
    if check.returncode:
        raise SystemExit("export refused:\n" + check.stderr)
    tmp = out.with_name(out.name + ".partial")
    subprocess.run(git + ["bundle", "create", str(tmp), ref], check=True, capture_output=True)
    heads = subprocess.run(git + ["bundle", "list-heads", str(tmp)], check=True, capture_output=True,
                           text=True).stdout.split()
    if heads != [oid, ref]:  # the branch moved after the check, or the bundle carries more
        tmp.unlink()
        raise SystemExit("bundle does not match the checked commit %s; nothing written" % oid[:12])
    subprocess.run(git + ["bundle", "verify", str(tmp)], check=True, capture_output=True)
    tmp.replace(out)
    return {"bundle": str(out), "refs": [ref], "commit": oid,
            "next": "on the other machine: git clone -b %s %s SHIV && cd SHIV && python3 -m shiv.setup"
                    % (branch, out.name)}


def main(argv=None):
    ap = argparse.ArgumentParser(prog="shiv.setup", allow_abbrev=False)
    ap.add_argument("cmd", nargs="?", choices=["export"])
    ap.add_argument("--check", action="store_true")
    ap.add_argument("--out")
    ap.add_argument("--branch", default="main")
    a = ap.parse_args(argv)
    if a.cmd == "export":
        if not a.out:
            ap.error("export needs --out FILE")
        print(json.dumps(export(a.out, a.branch), indent=1))
        return 0
    rows = setup(check=a.check)
    width = max(len(r["step"]) for r in rows)
    for r in rows:
        print("%-*s  %-16s %s" % (width, r["step"], r["status"], r["detail"]))
    return 1 if any(r["status"] in ("missing", "FAILED", "unavailable") and r["step"] in ("python", "git", "isolation")
                    for r in rows) else 0


if __name__ == "__main__":
    sys.exit(main())
