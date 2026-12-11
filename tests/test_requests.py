"""Unit tests for shiv.runner.requests.validate_request (synthetic data only)."""
import os as _os, tempfile as _tempfile  # every test run uses a throwaway runtime, even run alone
import sys as _sys
if not hasattr(_sys, "_shiv_test_home"):  # one fresh runtime per interpreter; nothing inherited can preset it
    _sys._shiv_test_home = _tempfile.mkdtemp(prefix="shiv-test-home-")
_os.environ["SHIV_HOME"] = _sys._shiv_test_home
import copy
import unittest

from shiv.runner.requests import ALLOWED_ROLES, validate_request


def make_parent(**overrides):
    parent = {"id": "P", "depth": 1, "scope": ["src"], "budget_tokens": 1000, "budget_seconds": 100}
    parent.update(overrides)
    return parent


def make_children():
    return [
        {"id": "c1", "state": "done", "budget_tokens": 600, "budget_seconds": 50},
        {"id": "c2", "state": "cancelled", "budget_tokens": 900, "budget_seconds": 90},
    ]


def make_request(**overrides):
    request = {"role": "specialist", "title": "x", "scope": ["src/a.py"], "depends_on": ["c1"],
               "budget_tokens": 400, "budget_seconds": 50}
    request.update(overrides)
    return request


def run(request=None, parent=None, children=None, **kwargs):
    return validate_request(make_parent() if parent is None else parent,
                            make_request() if request is None else request,
                            make_children() if children is None else children, **kwargs)


class SpecExamples(unittest.TestCase):
    def test_accepted(self):
        self.assertEqual(run(), [])

    def test_tokens_over_by_one(self):
        self.assertEqual(run(make_request(budget_tokens=401)), ["budget_tokens"])

    def test_depends_on_inactive_child(self):
        self.assertEqual(run(make_request(depends_on=["c2"])), ["depends_on"])

    def test_depth_two_default_max(self):
        self.assertIn("depth", run(parent=make_parent(depth=2)))

    def test_empty_request(self):
        self.assertEqual(run({}), ["budget_invalid", "role", "scope_empty", "title"])

    def test_nan_tokens(self):
        self.assertEqual(run(make_request(budget_tokens=float("nan"))), ["budget_invalid"])

    def test_active_child_without_budgets(self):
        self.assertEqual(run(children=make_children() + [{"id": "c3", "state": "running"}]),
                         ["budget_seconds", "budget_tokens"])

    def test_non_dict_child(self):
        self.assertEqual(run(children=make_children() + ["garbage"]), ["budget_seconds", "budget_tokens"])


class Interface(unittest.TestCase):
    def test_allowed_roles_is_exact_frozenset(self):
        self.assertIsInstance(ALLOWED_ROLES, frozenset)
        self.assertEqual(ALLOWED_ROLES, frozenset(
            {"architect", "coder", "tester", "validator", "evaluator", "specialist"}))

    def test_returns_sorted_unique_list(self):
        result = run(make_request(role="x", title="", scope=["/a", "b\\c", "../d", "lib"],
                                  depends_on=["nope", "also-nope"], budget_tokens=0,
                                  budget_seconds=1000), parent=make_parent(depth=5))
        self.assertIsInstance(result, list)
        self.assertEqual(result, sorted(set(result)))
        self.assertEqual(result, ["budget_invalid", "budget_seconds", "depends_on", "depth", "role",
                                  "scope_invalid", "scope_outside", "title"])

    def test_inputs_not_mutated(self):
        parent, request, children = make_parent(), make_request(scope=["./src/a/", "src"]), make_children()
        snapshot = copy.deepcopy((parent, request, children))
        validate_request(parent, request, children)
        self.assertEqual((parent, request, children), snapshot)

    def test_deterministic(self):
        self.assertEqual(run(make_request(title=" ")), run(make_request(title=" ")))


class Role(unittest.TestCase):
    def test_every_allowed_role_accepted(self):
        for role in ALLOWED_ROLES:
            with self.subTest(role=role):
                self.assertEqual(run(make_request(role=role)), [])

    def test_bad_roles(self):
        for role in (None, "", "Coder", "lead", 1, ["coder"], {"coder": 1}):
            with self.subTest(role=role):
                self.assertEqual(run(make_request(role=role)), ["role"])

    def test_missing_role(self):
        request = make_request()
        del request["role"]
        self.assertEqual(run(request), ["role"])


class Title(unittest.TestCase):
    def test_bad_titles(self):
        for title in ("", "   ", "\n\t", None, 5, b"x", ["x"]):
            with self.subTest(title=title):
                self.assertEqual(run(make_request(title=title)), ["title"])

    def test_missing_title(self):
        request = make_request()
        del request["title"]
        self.assertEqual(run(request), ["title"])

    def test_padded_title_ok(self):
        self.assertEqual(run(make_request(title="  t  ")), [])


class Scope(unittest.TestCase):
    def test_scope_empty(self):
        for scope in ([], None, "src/a.py", ("src/a.py",), {"src/a.py"}):
            with self.subTest(scope=scope):
                self.assertEqual(run(make_request(scope=scope)), ["scope_empty"])

    def test_missing_scope(self):
        request = make_request()
        del request["scope"]
        self.assertEqual(run(request), ["scope_empty"])

    def test_scope_invalid_entries(self):
        for entry in ("", None, 3, ["src"], "/src/a.py", "src\\a.py", "src/../etc", "..", "src/..",
                      "../src"):
            with self.subTest(entry=entry):
                self.assertEqual(run(make_request(scope=[entry])), ["scope_invalid"])

    def test_dotdot_only_as_component(self):
        for entry in ("src/a..b", "src/...", "src/..x/y"):
            with self.subTest(entry=entry):
                self.assertEqual(run(make_request(scope=[entry])), [])

    def test_invalid_entries_not_checked_for_outside(self):
        self.assertEqual(run(make_request(scope=["/etc", "src/ok.py"])), ["scope_invalid"])

    def test_invalid_and_outside_together(self):
        self.assertEqual(run(make_request(scope=["/etc", "lib/x.py"])), ["scope_invalid", "scope_outside"])

    def test_within_rules(self):
        inside = ["src", "src/", "./src", "././src/a.py", "src/a/b/c.py", "src//x"]
        outside = ["srcx", "lib", ".", "./", "lib/src"]
        for entry in inside:
            with self.subTest(entry=entry):
                self.assertEqual(run(make_request(scope=[entry])), [])
        for entry in outside:
            with self.subTest(entry=entry):
                self.assertEqual(run(make_request(scope=[entry])), ["scope_outside"])

    def test_prefix_is_not_within(self):
        parent = make_parent(scope=["src/a"])
        self.assertEqual(run(make_request(scope=["src/ab"]), parent=parent), ["scope_outside"])
        self.assertEqual(run(make_request(scope=["src/a/b"]), parent=parent), [])
        self.assertEqual(run(make_request(scope=["src/a"]), parent=parent), [])

    def test_parent_dot_allows_everything_valid(self):
        for parent_scope in (["."], ["./"], ["./."]):
            parent = make_parent(scope=parent_scope)
            for entry in ("anything/at/all", ".", "./x/"):
                with self.subTest(parent_scope=parent_scope, entry=entry):
                    self.assertEqual(run(make_request(scope=[entry]), parent=parent), [])

    def test_parent_entries_normalised(self):
        parent = make_parent(scope=["./lib/", "src/"])
        self.assertEqual(run(make_request(scope=["lib/x", "src"]), parent=parent), [])

    def test_any_parent_entry_suffices(self):
        parent = make_parent(scope=["lib", "src"])
        self.assertEqual(run(make_request(scope=["lib/a", "src/b"]), parent=parent), [])
        self.assertEqual(run(make_request(scope=["lib/a", "doc/b"]), parent=parent), ["scope_outside"])


class Depth(unittest.TestCase):
    def test_depth_boundaries(self):
        self.assertEqual(run(parent=make_parent(depth=0)), [])
        self.assertEqual(run(parent=make_parent(depth=1)), [])
        self.assertEqual(run(parent=make_parent(depth=2)), ["depth"])

    def test_custom_max_depth(self):
        self.assertEqual(run(parent=make_parent(depth=2), max_depth=3), [])
        self.assertEqual(run(parent=make_parent(depth=0), max_depth=0), ["depth"])


class Budgets(unittest.TestCase):
    def test_invalid_values(self):
        for value in (None, True, False, 0, 0.0, -1, -0.5, "10", [10], float("nan"), float("inf"),
                      float("-inf")):
            for field in ("budget_tokens", "budget_seconds"):
                with self.subTest(field=field, value=value):
                    self.assertEqual(run(make_request(**{field: value})), ["budget_invalid"])

    def test_missing_each(self):
        for field in ("budget_tokens", "budget_seconds"):
            request = make_request()
            del request[field]
            with self.subTest(field=field):
                self.assertEqual(run(request), ["budget_invalid"])

    def test_float_values_ok(self):
        self.assertEqual(run(make_request(budget_tokens=399.5, budget_seconds=0.5)), [])

    def test_equality_accepted(self):
        self.assertEqual(run(make_request(budget_tokens=400, budget_seconds=50)), [])

    def test_seconds_over(self):
        self.assertEqual(run(make_request(budget_seconds=50.01)), ["budget_seconds"])

    def test_inactive_children_not_counted(self):
        children = [{"id": "r", "state": "rejected", "budget_tokens": 10 ** 6, "budget_seconds": 10 ** 6},
                    {"id": "c", "state": "cancelled", "budget_tokens": 10 ** 6, "budget_seconds": 10 ** 6}]
        self.assertEqual(run(make_request(depends_on=[], budget_tokens=1000, budget_seconds=100),
                             children=children), [])

    def test_other_states_are_active(self):
        for state in ("running", "failed", "queued", "done", "Cancelled", ""):
            children = [{"id": "c1", "state": state, "budget_tokens": 1, "budget_seconds": 1}]
            with self.subTest(state=state):
                self.assertEqual(run(make_request(budget_tokens=1000, budget_seconds=100),
                                     children=children), ["budget_seconds", "budget_tokens"])

    def test_sum_across_active_children(self):
        children = [{"id": "a", "state": "done", "budget_tokens": 300, "budget_seconds": 30},
                    {"id": "b", "state": "running", "budget_tokens": 300.5, "budget_seconds": 30},
                    {"id": "c", "state": "rejected", "budget_tokens": 400, "budget_seconds": 40}]
        self.assertEqual(run(make_request(depends_on=[], budget_tokens=399.5, budget_seconds=40),
                             children=children), [])
        self.assertEqual(run(make_request(depends_on=[], budget_tokens=400, budget_seconds=41),
                             children=children), ["budget_seconds", "budget_tokens"])

    def test_valid_field_checked_when_other_invalid(self):
        self.assertEqual(run(make_request(budget_tokens=401, budget_seconds=None)),
                         ["budget_invalid", "budget_tokens"])
        self.assertEqual(run(make_request(budget_tokens="x", budget_seconds=51)),
                         ["budget_invalid", "budget_seconds"])

    def test_huge_int_is_valid_and_over(self):
        children = [{"id": "c1", "state": "done", "budget_tokens": 600.0, "budget_seconds": 50.0}]
        self.assertEqual(run(make_request(budget_tokens=10 ** 400), children=children), ["budget_tokens"])
        self.assertEqual(run(make_request(budget_seconds=10 ** 400), children=children), ["budget_seconds"])

    def test_no_children(self):
        self.assertEqual(run(make_request(depends_on=[], budget_tokens=1000, budget_seconds=100),
                             children=[]), [])
        self.assertEqual(run(make_request(depends_on=[], budget_tokens=1001), children=[]),
                         ["budget_tokens"])


class DependsOn(unittest.TestCase):
    def test_missing_means_empty(self):
        request = make_request()
        del request["depends_on"]
        self.assertEqual(run(request), [])

    def test_empty_list_ok(self):
        self.assertEqual(run(make_request(depends_on=[])), [])

    def test_present_not_list(self):
        for value in (None, "c1", ("c1",), {"c1"}, 1):
            with self.subTest(value=value):
                self.assertEqual(run(make_request(depends_on=value)), ["depends_on"])

    def test_unknown_or_bad_values(self):
        for value in (["c3"], ["c1", "c3"], [None], [1], [["c1"]], [{"id": "c1"}], ["C1"]):
            with self.subTest(value=value):
                self.assertEqual(run(make_request(depends_on=value)), ["depends_on"])

    def test_duplicates_ok(self):
        self.assertEqual(run(make_request(depends_on=["c1", "c1"])), [])

    def test_rejected_child_inactive(self):
        children = make_children() + [{"id": "c3", "state": "rejected", "budget_tokens": 0,
                                       "budget_seconds": 0}]
        self.assertEqual(run(make_request(depends_on=["c3"]), children=children), ["depends_on"])

    def test_retry_of_same_id_still_active(self):
        children = [{"id": "c1", "state": "cancelled", "budget_tokens": 0, "budget_seconds": 0},
                    {"id": "c1", "state": "running", "budget_tokens": 0, "budget_seconds": 0}]
        self.assertEqual(run(make_request(depends_on=["c1"]), children=children), [])


class UnknownChildSpend(unittest.TestCase):
    def test_unknown_field_values_fail_closed(self):
        for value in (None, True, "1", [1], float("nan"), float("inf"), float("-inf")):
            for field, code in (("budget_tokens", "budget_tokens"), ("budget_seconds", "budget_seconds")):
                child = {"id": "c3", "state": "done", "budget_tokens": 0, "budget_seconds": 0, field: value}
                with self.subTest(field=field, value=value):
                    self.assertEqual(run(children=make_children() + [child]), [code])

    def test_missing_one_field_fires_only_that_code(self):
        self.assertEqual(run(children=make_children() + [{"id": "c3", "state": "done", "budget_tokens": 0}]),
                         ["budget_seconds"])

    def test_inactive_child_with_unknown_spend_ignored(self):
        for state in ("rejected", "cancelled"):
            with self.subTest(state=state):
                self.assertEqual(run(children=make_children() + [{"id": "c3", "state": state}]), [])

    def test_non_dict_entries_are_active_and_unknown(self):
        for entry in (None, "c9", 5, ["rejected"], ("c1", "cancelled")):
            with self.subTest(entry=entry):
                self.assertEqual(run(children=make_children() + [entry]), ["budget_seconds", "budget_tokens"])

    def test_invalid_request_field_skips_its_budget_rule(self):
        children = make_children() + [{"id": "c3", "state": "running"}]
        self.assertEqual(run(make_request(budget_tokens=None), children=children),
                         ["budget_invalid", "budget_seconds"])

    def test_negative_known_child_spend_is_summed(self):
        children = make_children() + [{"id": "c3", "state": "done", "budget_tokens": -1, "budget_seconds": 0}]
        self.assertEqual(run(make_request(budget_tokens=401), children=children), [])


class DefensiveChildren(unittest.TestCase):
    def test_malformed_child_entries_do_not_raise(self):
        children = make_children() + [None, "c9", {"state": "done"}, {"id": ["x"], "state": "done"}]
        self.assertEqual(run(children=children), ["budget_seconds", "budget_tokens"])

    def test_depends_on_needs_str_id_of_active_dict_child(self):
        children = [{"id": "c1", "state": "done", "budget_tokens": 0, "budget_seconds": 0},
                    {"id": 7, "state": "done", "budget_tokens": 0, "budget_seconds": 0}, "c9"]
        self.assertEqual(run(make_request(depends_on=["c1"]), children=children),
                         ["budget_seconds", "budget_tokens"])
        for deps in ([7], ["7"], ["c9"]):
            with self.subTest(deps=deps):
                self.assertEqual(run(make_request(depends_on=deps), children=children),
                                 ["budget_seconds", "budget_tokens", "depends_on"])

    def test_depends_on_child_without_state(self):
        children = [{"id": "c1", "budget_tokens": 0, "budget_seconds": 0}]
        self.assertEqual(run(children=children), [])

    def test_child_without_state_is_active(self):
        children = [{"id": "c1", "budget_tokens": 600, "budget_seconds": 50}]
        self.assertEqual(run(children=children), [])
        self.assertEqual(run(make_request(budget_tokens=401), children=children), ["budget_tokens"])


class ExactBudgets(unittest.TestCase):
    """The budget rule is exact: no float rounding, no overflow shortcut."""

    def test_huge_int_with_float_spend_admitted(self):
        children = [{"id": "c1", "state": "running", "budget_tokens": 600.0, "budget_seconds": 1}]
        self.assertEqual(run(make_request(budget_tokens=10**400, budget_seconds=1),
                             make_parent(budget_tokens=10**401), children), [])

    def test_tiny_excess_refused(self):
        children = [{"id": "c1", "state": "running", "budget_tokens": 1, "budget_seconds": 100}]
        self.assertEqual(run(make_request(budget_tokens=1, budget_seconds=1e-15), make_parent(), children),
                         ["budget_seconds"])


if __name__ == "__main__":
    unittest.main()
