"""Mutation scoring: how many seeded defects does a test suite catch?

Used to score the tester role. Mutants are single AST edits of the target module (comparison flips,
+/- swaps, and/or swaps, boolean flips, small-int shifts, `not` removal, return-None). The
unmutated code must pass the suite first, or the score is invalid. Some mutants are equivalent to
the original, so the catch rate is a lower bound.
"""
from __future__ import annotations

import ast
import copy
import shutil

from shiv.runner.procs import expected_tests, pinned_worktree, run_unittest

CMP_SWAP = {ast.Lt: ast.GtE, ast.GtE: ast.Lt, ast.Gt: ast.LtE, ast.LtE: ast.Gt, ast.Eq: ast.NotEq,
            ast.NotEq: ast.Eq, ast.In: ast.NotIn, ast.NotIn: ast.In, ast.Is: ast.IsNot,
            ast.IsNot: ast.Is}
BIN_SWAP = {ast.Add: ast.Sub, ast.Sub: ast.Add}
BOOL_SWAP = {ast.And: ast.Or, ast.Or: ast.And}


class _Mutator(ast.NodeTransformer):
    """Counts mutation points; when target == index, applies that one mutation."""

    def __init__(self, target=-1):
        self.index = 0
        self.target = target
        self.applied = None

    def _hit(self, label, node):
        hit = self.index == self.target
        if hit:
            self.applied = "%s @ line %s" % (label, getattr(node, "lineno", "?"))
        self.index += 1
        return hit

    def visit_Compare(self, node):
        self.generic_visit(node)
        for i, op in enumerate(node.ops):
            if type(op) in CMP_SWAP and self._hit("compare %s" % type(op).__name__, node):
                node.ops[i] = CMP_SWAP[type(op)]()
        return node

    def visit_BinOp(self, node):
        self.generic_visit(node)
        if type(node.op) in BIN_SWAP and self._hit("binop %s" % type(node.op).__name__, node):
            node.op = BIN_SWAP[type(node.op)]()
        return node

    def visit_BoolOp(self, node):
        self.generic_visit(node)
        if type(node.op) in BOOL_SWAP and self._hit("boolop %s" % type(node.op).__name__, node):
            node.op = BOOL_SWAP[type(node.op)]()
        return node

    def visit_UnaryOp(self, node):
        self.generic_visit(node)
        if isinstance(node.op, ast.Not) and self._hit("drop not", node):
            return node.operand
        return node

    def visit_Constant(self, node):
        if isinstance(node.value, bool):
            if self._hit("bool %s" % node.value, node):
                return ast.copy_location(ast.Constant(value=not node.value), node)
        elif isinstance(node.value, int) and abs(node.value) <= 10:
            if self._hit("int %s" % node.value, node):
                return ast.copy_location(ast.Constant(value=node.value + 1), node)
        return node

    def visit_Return(self, node):
        self.generic_visit(node)
        if node.value is not None and not (isinstance(node.value, ast.Constant)
                                           and node.value.value is None):
            if self._hit("return None", node):
                return ast.copy_location(ast.Return(value=ast.Constant(value=None)), node)
        return node

    def visit_Expr(self, node):  # leave docstrings and bare expressions alone
        return node


def mutants(source, limit=40):
    """[(label, mutated source)], at most `limit`, spread evenly over the mutation points."""
    tree = ast.parse(source)
    counter = _Mutator()
    counter.visit(copy.deepcopy(tree))
    total = counter.index
    if total == 0:
        return []
    step = max(1, total / float(limit))
    picks = sorted({int(i * step) for i in range(min(limit, total))})
    out = []
    for target in picks:
        m = _Mutator(target)
        new = ast.fix_missing_locations(m.visit(copy.deepcopy(tree)))
        out.append((m.applied, ast.unparse(new)))
    return out


def score(repo, commit, suite_dir, target, timeout_each=60, limit=40):
    """Run the frozen suite on the clean candidate, then on each mutant of `target`.

    Outcomes per mutant:
      behavioral_kill  some expected test failed or errored, the rest ran   (counts as caught)
      error_kill       suite-level failure: import/discovery error, missing tests, no tests
      timeout          hit the per-run time limit
      survived         every expected test passed (may be an equivalent mutant)
      invalid          the mutant does not compile
    catch_rate = behavioral_kill / (behavioral_kill + survived); denominators are reported.
    """
    import time
    t0 = time.monotonic()
    expected = expected_tests(suite_dir)
    with pinned_worktree(repo, commit) as wt:
        dest = wt / "tests_acceptance"
        shutil.copytree(suite_dir, dest, dirs_exist_ok=True)
        (dest / "__init__.py").touch()
        path = wt / target
        original = path.read_text(encoding="utf-8")
        base = run_unittest(wt, "tests_acceptance", timeout_each, expected=expected)
        if not base["ok"]:
            return {"valid": False, "reason": "suite does not pass on the clean candidate",
                    "baseline": base, "seconds": round(time.monotonic() - t0, 1)}
        results = []
        for label, text in mutants(original, limit):
            try:
                compile(text, str(target), "exec")
            except SyntaxError:
                results.append({"mutant": label, "outcome": "invalid"})
                continue
            path.write_text(text, encoding="utf-8")
            r = run_unittest(wt, "tests_acceptance", timeout_each, expected=expected)
            if r["timed_out"]:
                outcome = "timeout"
            elif r["ok"]:
                outcome = "survived"
            elif r["problems"]:
                outcome = "error_kill"
            else:
                outcome = "behavioral_kill"
            results.append({"mutant": label, "outcome": outcome, "failed": r["failed"][:5]})
        path.write_text(original, encoding="utf-8")
    counts = {k: sum(1 for r in results if r["outcome"] == k)
              for k in ("behavioral_kill", "error_kill", "timeout", "survived", "invalid")}
    denom = counts["behavioral_kill"] + counts["survived"]
    return {"valid": True, "baseline_tests": base["ran"], "mutants": len(results), "counts": counts,
            "catch_rate": round(counts["behavioral_kill"] / denom, 3) if denom else None,
            "catch_rate_basis": "behavioral_kill / (behavioral_kill + survived); error_kill, "
                                "timeout and invalid excluded; survivors may be equivalent",
            "survivors": [r["mutant"] for r in results if r["outcome"] == "survived"],
            "results": results, "seconds": round(time.monotonic() - t0, 1)}
