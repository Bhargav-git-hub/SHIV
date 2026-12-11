"""Check that an unslop rewrite kept every fact.

Compares a rewritten Markdown file with its original and reports what went missing:
  - fact tokens: numbers, IDs (ABC-12), merge-request refs (!21), URLs, paths, `code spans`
  - fenced code blocks and blockquote lines (must be byte-identical, as multisets)
  - table rows and headings (counts must not drop)
A repeated value may be dropped (a removed restatement), but every distinct value must survive.

  python3 -m shiv.unslop_check ORIGINAL REWRITTEN [ORIGINAL REWRITTEN ...]
Exit 0 if every pair passes, 1 otherwise.
"""
from __future__ import annotations

import re
import sys
from collections import Counter

FENCE = re.compile(r"^```.*?^```", re.S | re.M)
TOKENS = re.compile(
    r"`[^`\n]+`"                                  # code spans
    r"|https?://\S+"                              # URLs
    r"|![0-9]+\b"                                 # merge-request refs
    r"|\b[A-Z][A-Z0-9]*(?:-[A-Z0-9]+)*-[0-9]+\b"  # IDs such as ABC-27, FP-X12-0101
    r"|(?:~|\.{0,2})/?[\w.-]+(?:/[\w.-]+)+/?"     # paths
    r"|\b[0-9][0-9.,:%x/-]*[0-9%]\b|\b[0-9]\b")   # numbers, dates, times, versions


def facts(text):
    body = FENCE.sub(" ", text)
    return {t.strip(".,;:)(") for t in TOKENS.findall(body)} - {""}


def check(original, rewritten):
    """List of problems; empty means the rewrite kept every fact."""
    problems = []
    missing = sorted(facts(original) - facts(rewritten))
    if missing:
        problems.append("missing values: " + ", ".join(missing[:25]) + (" ..." if len(missing) > 25 else ""))
    if Counter(FENCE.findall(original)) != Counter(FENCE.findall(rewritten)):
        problems.append("a fenced code block changed")
    quotes = lambda t: Counter(l for l in FENCE.sub(" ", t).splitlines() if l.startswith(">"))
    if quotes(original) != quotes(rewritten):
        problems.append("a blockquote line changed")
    rows = lambda t: sum(1 for l in FENCE.sub(" ", t).splitlines() if l.lstrip().startswith("|"))
    if rows(rewritten) < rows(original):
        problems.append("table rows dropped (%d -> %d)" % (rows(original), rows(rewritten)))
    heads = lambda t: sum(1 for l in FENCE.sub(" ", t).splitlines() if re.match(r"#{1,6} ", l))
    if heads(rewritten) < heads(original):
        problems.append("headings dropped (%d -> %d)" % (heads(original), heads(rewritten)))
    return problems


def main(argv):
    if len(argv) < 2 or len(argv) % 2:
        print(__doc__)
        return 2
    bad = 0
    for orig, new in zip(argv[::2], argv[1::2]):
        problems = check(open(orig, encoding="utf-8", errors="replace").read(),
                         open(new, encoding="utf-8", errors="replace").read())
        if problems:
            bad += 1
            print("FAIL %s\n  " % new + "\n  ".join(problems))
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
