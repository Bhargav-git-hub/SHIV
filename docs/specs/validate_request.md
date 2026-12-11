# Spec v1.2: `validate_request` (module `shiv/runner/requests.py`)

v1.1: non-finite budgets are invalid; a child whose spend is unknown fails closed; malformed child entries are defined.
v1.2 (no behaviour change, written down): arithmetic, overflow and `./` rules below; the runner guarantees a well-formed parent.

A lead agent asks the orchestrator to start a child task. `validate_request` decides whether the
request is admissible. It is a pure function: no I/O, no randomness, and it must not modify its inputs.

## Interface

```python
ALLOWED_ROLES = frozenset({"architect", "coder", "tester", "validator", "evaluator", "specialist"})

def validate_request(parent: dict, request: dict, children: list, max_depth: int = 2) -> list:
    """Return the sorted list of unique error codes; an empty list means the request is accepted."""
```

### Inputs
- `parent`: `{"id": str, "depth": int, "scope": [str, ...], "budget_tokens": int, "budget_seconds": int|float}`
  (always well-formed: the runner refuses a CEO without a scope or with budgets that are not finite and above 0, and every other parent was itself admitted through this function).
- `request`: `{"role", "title", "scope", "depends_on", "budget_tokens", "budget_seconds"}`; any key may be
  missing or have a wrong type. `depends_on` missing means `[]`.
- `children`: the parent's existing child tasks (including retries), each
  `{"id": str, "state": str, "budget_tokens": int|float, "budget_seconds": int|float}`.
  A child whose `state` is `"rejected"` or `"cancelled"` is **inactive**; every other child is **active**,
  including a child with no `state` and any entry that is not a `dict` (its spend is unknown).

## Error codes and rules
Each rule adds its code at most once. The result is `sorted(set(codes))`.

| Code | Added when |
|---|---|
| `role` | `request["role"]` is missing or not in `ALLOWED_ROLES` |
| `title` | `title` is missing, not a `str`, or empty after `.strip()` |
| `scope_empty` | `scope` is missing, not a `list`, or an empty list |
| `scope_invalid` | `scope` is a non-empty list and at least one entry is not a non-empty `str`, starts with `/`, contains a backslash `\`, or has a `..` path component (split on `/`) |
| `scope_outside` | at least one *valid* scope entry is not within the parent scope (invalid entries are not checked for this rule) |
| `depth` | `parent["depth"] + 1 > max_depth` |
| `budget_invalid` | `budget_tokens` or `budget_seconds` is missing, a `bool`, not an `int`/`float`, not finite (NaN, +inf, -inf), or `<= 0` |
| `budget_tokens` | `budget_tokens` is valid and either some active child's `budget_tokens` is unknown (see Budget sums), or (sum of `budget_tokens` of active children) + request `budget_tokens` > `parent["budget_tokens"]` |
| `budget_seconds` | same as `budget_tokens`, for seconds |
| `depends_on` | `depends_on` is present and not a `list`, or contains any value that is not a `str` equal to the `str` `id` of an active `dict` child |

### "Within the parent scope"
Normalise every path (request and parent) by removing a leading `./` (repeatedly) and trailing `/`
characters; the bare `.` stays `.`. A normalised entry `p` is within a parent entry `q` when
`q == "."`, or `p == q`, or `p` starts with `q + "/"`. An entry is within the parent scope when it is
within at least one parent entry. (So `src/ab` is **not** within `src/a`.)

### Budget sums
Each budget rule is evaluated only when that request field is valid (`budget_invalid` covers invalid
fields; a valid `budget_tokens` is still checked when `budget_seconds` is invalid, and vice versa).
A child's budget field is **unknown** when the child is not a `dict`, or the field is missing, a `bool`,
not an `int`/`float`, or not finite. One active child with an unknown field makes that field's budget
code fire, whatever the sums (fail closed: unknown spend may already exceed the parent). Equality is
allowed: a sum equal to the parent budget is accepted.

## Examples
- Parent `{"id": "P", "depth": 1, "scope": ["src"], "budget_tokens": 1000, "budget_seconds": 100}`,
  children `[{"id": "c1", "state": "done", "budget_tokens": 600, "budget_seconds": 50},
  {"id": "c2", "state": "cancelled", "budget_tokens": 900, "budget_seconds": 90}]`,
  request `{"role": "specialist", "title": "x", "scope": ["src/a.py"], "depends_on": ["c1"],
  "budget_tokens": 400, "budget_seconds": 50}` → `[]`.
- Same, with request `budget_tokens` 401 → `["budget_tokens"]`.
- Same, with `"depends_on": ["c2"]` → `["depends_on"]` (c2 is inactive).
- Parent depth 2 with default `max_depth` → contains `"depth"`.
- Request `{}` (everything missing) with a depth-1 parent → `["budget_invalid", "role", "scope_empty", "title"]`.
- Example 1 with request `budget_tokens` `float("nan")` → `["budget_invalid"]`.
- Example 1 with an extra active child `{"id": "c3", "state": "running"}` (no budgets) → `["budget_seconds", "budget_tokens"]`.
- Example 1 with an extra child entry `"garbage"` (not a dict) → `["budget_seconds", "budget_tokens"]`.

## Arithmetic and normalisation (v1.2)
- Budget sums use Python's built-in `sum()` over the active children's values, then the request
  value is added, and the result is compared with `>` to the parent budget; equality is accepted.
  On Python 3.12 and later `sum()` of floats uses compensated summation, so a float result can
  differ in the last bits from naive left-to-right addition (and between Python versions).
  Exact limits need integer values throughout (children, request and parent).
- If that sum raises `OverflowError` (an `int` beyond float range combined with a `float`), the
  matching budget code fires (fail closed).
- `math.isfinite` is applied to `float` values only; every `int` counts as finite.
- Scope normalisation: a leading `./` is removed repeatedly and trailing `/` characters are
  stripped; an entry that becomes empty this way (`./`, `.//`) means `.`. Inner `//` and `/./` are
  not normalised, so such entries only match a parent entry spelled the same way.
