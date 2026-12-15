"""A tiny, explainable rule engine.

Conditions are JSON:
    {"fact": "score", "op": ">=", "value": "$sql_threshold"}
    {"all": [...]}, {"any": [...]}, {"not": {...}}
``$name`` resolves to ``params.name``. A null fact never satisfies a
comparison (a lead with no demo request is not "demo within 14 days").

Every evaluation returns ``(matched, explanation)`` so the pipeline can store
*why* each rule did or did not fire: the decision trace behind `explain`.
"""
from __future__ import annotations

import operator
import string
from typing import Any, Dict, List, Optional, Tuple

_OPS = {
    "==": operator.eq, "!=": operator.ne, ">": operator.gt, ">=": operator.ge,
    "<": operator.lt, "<=": operator.le,
    "in": lambda a, b: a in b, "not_in": lambda a, b: a not in b,
}


def _resolve(value: Any, params: Dict[str, Any]) -> Any:
    if isinstance(value, str) and value.startswith("$"):
        return params[value[1:]]
    return value


def evaluate(cond: Optional[dict], facts: Dict[str, Any], params: Dict[str, Any]) -> Tuple[bool, str]:
    if cond is None:
        return True, "always (catch-all)"
    if "all" in cond:
        whys = []
        for child in cond["all"]:
            ok, why = evaluate(child, facts, params)
            if not ok:
                return False, why
            whys.append(why)
        return True, " AND ".join(whys)
    if "any" in cond:
        whys = []
        for child in cond["any"]:
            ok, why = evaluate(child, facts, params)
            if ok:
                return True, why
            whys.append(why)
        return False, "none of [" + " | ".join(whys) + "]"
    if "not" in cond:
        ok, why = evaluate(cond["not"], facts, params)
        return (not ok), f"NOT({why})"

    fact, op = cond["fact"], cond["op"]
    actual = facts[fact]
    if op == "is_null":
        return actual is None, f"{fact} is null (actual: {actual})"
    if op == "not_null":
        return actual is not None, f"{fact} is not null (actual: {actual})"
    expected = _resolve(cond.get("value"), params)
    ok = False if actual is None else bool(_OPS[op](actual, expected))
    label = cond.get("value") if isinstance(cond.get("value"), str) and \
        str(cond.get("value")).startswith("$") else expected
    shown = f"{label}={expected}" if label != expected else f"{expected}"
    return ok, f"{fact} {op} {shown} (actual: {actual})"


def choose(choices: List[dict], facts: Dict[str, Any], params: Dict[str, Any]) -> dict:
    """First entry whose ``when`` matches; the last entry is a default."""
    for c in choices:
        if evaluate(c.get("when"), facts, params)[0]:
            return c
    return choices[-1]


class _SafeFormatter(string.Formatter):
    def get_value(self, key, args, kwargs):  # type: ignore[override]
        v = kwargs.get(key)
        return "n/a" if v is None else v


_FMT = _SafeFormatter()


def render(template: str, facts: Dict[str, Any], params: Dict[str, Any]) -> str:
    return _FMT.format(template, **{**params, **facts}).strip()
