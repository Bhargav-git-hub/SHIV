"""Run one command inside the isolation backend: the only way an engine's shell may run project code.

  python3 <repo>/shiv/isolated.py [-C DIR] [--timeout S] -- CMD ARGS...

`python3` inside is the interpreter that started the launcher. The folder (the current one, or -C)
is readable and never writable; only a throwaway home and TMPDIR are writable. No network. Output is
the command's; the exit code is the command's, or 2 when containment reported a problem. Run it by
absolute path, so a checkout under review cannot replace it. Writable runs are for the runner only.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))  # this checkout's shiv, not the reviewed one

from shiv.runner.procs import IsolationError, run_isolated  # noqa: E402
from shiv.telemetry.collect import SHIV_HOME  # noqa: E402

LAUNCHER = Path(__file__).resolve()


def allowed_roots():
    """Where commands may run: Shiv's review and run folders and the worktrees runs created. Never
    the home folder itself, so a `cd` cannot make home readable."""
    roots = [(SHIV_HOME / "reviews").resolve(), (SHIV_HOME / "runs").resolve()]
    try:
        from shiv.runner.store import Store
        st = Store()
        for r in st.runs():
            roots += [Path(e["data"]["path"]).resolve() for e in st.events(r["id"], "worktree_created")]
    except Exception:  # noqa: BLE001 - no run database yet: reviews and runs only
        pass
    return roots


def main(argv=None):
    ap = argparse.ArgumentParser(prog="shiv.isolated", allow_abbrev=False)
    ap.add_argument("-C", dest="folder", default=".")
    ap.add_argument("--timeout", type=float, default=600)
    ap.add_argument("cmd", nargs=argparse.REMAINDER)
    a = ap.parse_args(argv)
    cmd = a.cmd[1:] if a.cmd[:1] == ["--"] else a.cmd
    if not cmd:
        ap.error("give a command after --")
    cwd = Path(a.folder).resolve()
    if not cwd.is_dir():
        ap.error("-C %s is not a folder" % a.folder)
    roots = allowed_roots()
    if not any(cwd == r or r in cwd.parents for r in roots):
        print("shiv.isolated: %s is not a Shiv review, run or task worktree folder" % cwd, file=sys.stderr)
        return 2
    try:
        # `python3` inside means the interpreter that started this launcher, not the system default
        res = run_isolated(cmd, cwd, [], a.timeout,
                           env={"PATH": "%s:/usr/bin:/bin" % Path(sys.executable).parent})
    except IsolationError as exc:
        print("shiv.isolated: %s" % exc, file=sys.stderr)
        return 2
    sys.stdout.write(res["output"])
    for p in res["problems"]:
        print("shiv.isolated: %s" % p, file=sys.stderr)
    if res["problems"] or res["exit"] is None:
        return 2
    return res["exit"]


if __name__ == "__main__":
    sys.exit(main())
