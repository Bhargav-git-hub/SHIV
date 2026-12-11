"""Tests never touch the real runtime: SHIV_HOME points at a throwaway folder for the whole run.
(Set before any shiv module is imported; shiv reads SHIV_HOME once, at import.)"""
import os
import tempfile

import sys
if not hasattr(sys, "_shiv_test_home"):  # one fresh runtime per interpreter; nothing inherited can preset it
    sys._shiv_test_home = tempfile.mkdtemp(prefix="shiv-test-home-")
os.environ["SHIV_HOME"] = sys._shiv_test_home
