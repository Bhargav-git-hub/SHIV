"""Tests never touch the real runtime: SHIV_HOME points at a throwaway folder for the whole run.
(Set before any shiv module is imported; shiv reads SHIV_HOME once, at import.)

Tests that need what a sandbox may refuse (a nested sandbox, a localhost socket, ps, Directory
Services) carry @outside_sandbox(...): they skip only when this process already runs inside a
sandbox, such as an engine's `run` tool or Claude Code's sandboxed shell, and that sandbox refuses
the need. Outside one they run, so a broken isolation backend still fails."""
import ctypes
import os
import socket
import subprocess
import tempfile
import unittest

import sys
if not hasattr(sys, "_shiv_test_home"):  # one fresh runtime per interpreter; nothing inherited can preset it
    sys._shiv_test_home = tempfile.mkdtemp(prefix="shiv-test-home-")
os.environ["SHIV_HOME"] = sys._shiv_test_home


def _inside_sandbox():
    if sys.platform != "darwin":
        return False  # shortcut: no check for a Linux (bwrap) sandbox yet; add one when trials run there
    try:
        check = ctypes.CDLL("/usr/lib/libSystem.B.dylib").sandbox_check
    except (OSError, AttributeError):
        return False
    check.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int]
    check.restype = ctypes.c_int
    return check(os.getpid(), None, 0) == 1  # 1: this process is sandboxed


INSIDE_SANDBOX = _inside_sandbox()


def outside_sandbox(needs, works=None):
    """Skip the test or class inside a sandbox that refuses what it needs. `works` probes a need some
    sandboxes allow; without it (a nested sandbox, which no macOS sandbox allows) being inside is enough."""
    return unittest.skipIf(INSIDE_SANDBOX and not (works and works()),
                           "needs %s, which a sandbox refuses" % needs)


def isolation_incidental(obj):
    """Opt in a test whose assertions do not depend on Shiv's own sandbox: put it on the test method
    and on its class. Inside a sandbox, which refuses a nested one, the marked tests then run isolated
    commands unwrapped, still confined by the outer sandbox; the class part starts this before setUp,
    which some classes use to run isolated commands. Unmarked tests, and every test outside a
    sandbox, are unchanged."""
    if not isinstance(obj, type):
        obj.isolation_incidental = True
        return obj
    if not INSIDE_SANDBOX:
        return obj
    from unittest import mock
    from shiv.runner import procs
    set_up = obj.setUp

    def setUp(self):
        if getattr(getattr(self, self._testMethodName), "isolation_incidental", False):
            for p in (mock.patch.object(procs, "qualified", lambda: True),
                      mock.patch.object(procs, "_wrap", lambda cmd, *a, **k: list(cmd))):
                p.start()
                self.addCleanup(p.stop)
        set_up(self)
    obj.setUp = setUp
    return obj


def loopback():
    try:
        with socket.socket() as srv, socket.socket() as client:
            srv.bind(("127.0.0.1", 0))
            srv.listen(1)
            client.settimeout(2)
            client.connect(srv.getsockname())
        return True
    except OSError:
        return False


def _runs(*cmd):
    try:
        return subprocess.run(cmd, capture_output=True, timeout=30).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def ps_runs():
    return _runs("ps", "-p", str(os.getpid()))


def directory_services():
    return _runs("/usr/bin/dscl", ".", "-read", "/Users/root", "NFSHomeDirectory")
