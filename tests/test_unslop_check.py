import os as _os, tempfile as _tempfile  # every test run uses a throwaway runtime, even run alone
import sys as _sys
if not hasattr(_sys, "_shiv_test_home"):  # one fresh runtime per interpreter; nothing inherited can preset it
    _sys._shiv_test_home = _tempfile.mkdtemp(prefix="shiv-test-home-")
_os.environ["SHIV_HOME"] = _sys._shiv_test_home
import unittest

from shiv.unslop_check import check

ORIG = """# Plan
It is worth noting that run ABC-27 on 2026-12-09 used `tool run` and MR !21 (89 of 143 tests).
> "keep it simple" - owner
| a | b |
|---|---|
| 1 | 2 |
```
code stays
```
See https://example.com/x and repos/a/b.py.
"""


class UnslopCheck(unittest.TestCase):
    def test_clean_rewrite_passes(self):
        new = ORIG.replace("It is worth noting that run", "Run")
        self.assertEqual(check(ORIG, new), [])

    def test_lost_fact_is_reported(self):
        new = ORIG.replace("89 of 143", "most")
        self.assertTrue(any("143" in p for p in check(ORIG, new)))

    def test_changed_quote_and_code_and_rows(self):
        new = ORIG.replace('"keep it simple"', '"keep it short"').replace("code stays", "code moved")
        new = new.replace("| 1 | 2 |\n", "")
        problems = " ".join(check(ORIG, new))
        for part in ("blockquote", "code block", "table rows"):
            self.assertIn(part, problems)


if __name__ == "__main__":
    unittest.main()
