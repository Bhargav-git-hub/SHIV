"""Admission check for a lead agent's request to start a child task.

`validate_request` is a pure function: no I/O, no randomness, and it never modifies its inputs.
It returns the sorted list of unique error codes; an empty list means the request is accepted.
"""
from __future__ import annotations

import math
from fractions import Fraction

ALLOWED_ROLES = frozenset({"architect", "coder", "tester", "validator", "evaluator", "specialist"})

INACTIVE_STATES = ("rejected", "cancelled")


def _normalise(path: str) -> str:
    """Remove leading './' (repeatedly) and trailing '/'; a path that reduces to nothing is '.'."""
    while path.startswith("./"):
        path = path[2:]
    path = path.rstrip("/")
    return path or "."


def _is_valid_scope_entry(entry) -> bool:
    if not isinstance(entry, str) or not entry:
        return False
    if entry.startswith("/") or "\\" in entry:
        return False
    return ".." not in entry.split("/")


def _within(path: str, parent_paths) -> bool:
    for q in parent_paths:
        if q == "." or path == q or path.startswith(q + "/"):
            return True
    return False


def _is_number(value) -> bool:
    """An int or a finite float (bool is not a number here)."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    return not isinstance(value, float) or math.isfinite(value)  # isfinite overflows on huge ints


def validate_request(parent: dict, request: dict, children: list, max_depth: int = 2) -> list:
    """Return the sorted list of unique error codes; an empty list means the request is accepted."""
    if not isinstance(request, dict):
        request = {}
    if not isinstance(children, (list, tuple)):
        children = ()
    codes = set()

    role = request.get("role")
    if not isinstance(role, str) or role not in ALLOWED_ROLES:
        codes.add("role")

    title = request.get("title")
    if not isinstance(title, str) or not title.strip():
        codes.add("title")

    scope = request.get("scope")
    if not isinstance(scope, list) or not scope:
        codes.add("scope_empty")
    else:
        parent_paths = [_normalise(q) for q in parent["scope"]]
        for entry in scope:
            if not _is_valid_scope_entry(entry):
                codes.add("scope_invalid")
            elif not _within(_normalise(entry), parent_paths):
                codes.add("scope_outside")

    if parent["depth"] + 1 > max_depth:
        codes.add("depth")

    # Only a dict child with an inactive state is inactive; any other entry may still be spending.
    active = [c for c in children if not (isinstance(c, dict) and c.get("state") in INACTIVE_STATES)]

    for field in ("budget_tokens", "budget_seconds"):
        value = request.get(field)
        if not _is_number(value) or value <= 0:
            codes.add("budget_invalid")
            continue
        spends = [c.get(field) if isinstance(c, dict) else None for c in active]
        if not all(_is_number(s) for s in spends):
            codes.add(field)  # fail closed: an unknown spend may already exceed the parent
            continue
        # exact: ints and finite floats convert to Fraction without loss, so no float rounding or overflow
        if sum(map(Fraction, spends)) + Fraction(value) > Fraction(parent[field]):
            codes.add(field)

    if "depends_on" in request:
        depends_on = request["depends_on"]
        if not isinstance(depends_on, list):
            codes.add("depends_on")
        else:
            active_ids = {c["id"] for c in active if isinstance(c, dict) and isinstance(c.get("id"), str)}
            if any(not isinstance(dep, str) or dep not in active_ids for dep in depends_on):
                codes.add("depends_on")

    return sorted(codes)
