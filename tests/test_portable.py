"""The repo stays free of machine-specific paths, and export refuses to write inside the repo."""
import os as _os, tempfile as _tempfile  # every test run uses a throwaway runtime, even run alone
import sys as _sys
if not hasattr(_sys, "_shiv_test_home"):  # one fresh runtime per interpreter; nothing inherited can preset it
    _sys._shiv_test_home = _tempfile.mkdtemp(prefix="shiv-test-home-")
_os.environ["SHIV_HOME"] = _sys._shiv_test_home
import subprocess
import unittest
from pathlib import Path

from shiv import setup
from shiv.telemetry.collect import REPO_ROOT

# install_walls.sh looks up the owner's home with dscl ("/Users/$OWNER"): a lookup, not a fixed path
ALLOWED = {"scripts/install_walls.sh"}


class Portable(unittest.TestCase):
    def test_no_home_paths_in_tracked_files(self):
        home = str(Path.home())
        out = subprocess.run(["git", "-C", str(REPO_ROOT), "grep", "-n", "-I", "-F", "-e", home, "-e", "/Users/",
                              "--", ".", ":!tests"], capture_output=True, text=True).stdout
        bad = [line for line in out.splitlines() if line.split(":", 1)[0] not in ALLOWED]
        self.assertEqual(bad, [])

    def test_export_refuses_a_bundle_inside_the_repo(self):
        with self.assertRaises(SystemExit):
            setup.export(REPO_ROOT / "x.bundle")


if __name__ == "__main__":
    unittest.main()
