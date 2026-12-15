"""Load and validate a rulebook (config/rules_*.json).

The rulebook is data, not code: thresholds, scoring weights, SLAs, the stage
list and the ordered routing rules all live in one JSON file with a version.
We validate it up front so a typo fails the run before any data is touched.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any, Dict, Iterator

from .facts import FACT_NAMES


class RuleConfigError(Exception):
    pass


def _walk_conditions(cond: Any) -> Iterator[dict]:
    if cond is None:
        return
    if not isinstance(cond, dict):
        raise RuleConfigError(f"condition must be an object, got {cond!r}")
    if "all" in cond or "any" in cond:
        for child in cond.get("all", cond.get("any")):
            yield from _walk_conditions(child)
    elif "not" in cond:
        yield from _walk_conditions(cond["not"])
    else:
        yield cond


def rules_hash(cfg: Dict[str, Any]) -> str:
    canonical = json.dumps(cfg, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def validate(cfg: Dict[str, Any]) -> None:
    for key in ("version", "params", "scoring", "sla_days", "teams", "stages", "rules",
                "segment_teams", "contact_policy"):
        if key not in cfg:
            raise RuleConfigError(f"rulebook is missing '{key}'")
    params, teams, stages = cfg["params"], set(cfg["teams"]), cfg["stages"]
    for seg_team in cfg["segment_teams"].values():
        if seg_team not in teams:
            raise RuleConfigError(f"segment team '{seg_team}' is not in teams")

    def check_cond(cond: Any, where: str) -> None:
        for leaf in _walk_conditions(cond):
            if leaf.get("fact") not in FACT_NAMES:
                raise RuleConfigError(f"{where}: unknown fact '{leaf.get('fact')}'")
            if leaf.get("op") not in {"==", "!=", ">", ">=", "<", "<=", "in", "not_in",
                                      "is_null", "not_null"}:
                raise RuleConfigError(f"{where}: unknown operator '{leaf.get('op')}'")
            v = leaf.get("value")
            if isinstance(v, str) and v.startswith("$") and v[1:] not in params:
                raise RuleConfigError(f"{where}: unknown parameter '{v}'")

    def check_choice_list(choices: Any, where: str) -> None:
        if not choices or "when" in choices[-1]:
            raise RuleConfigError(f"{where}: the last entry must have no 'when' (a default)")
        for c in choices:
            check_cond(c.get("when"), where)

    ids = set()
    for i, rule in enumerate(cfg["rules"]):
        rid = rule.get("id", f"#{i}")
        if rid in ids:
            raise RuleConfigError(f"duplicate rule id {rid}")
        ids.add(rid)
        if rule.get("stage") not in stages:
            raise RuleConfigError(f"{rid}: stage '{rule.get('stage')}' is not declared in stages")
        team = rule.get("team")
        if isinstance(team, str) and team not in teams:
            raise RuleConfigError(f"{rid}: team '{team}' is not in teams")
        if not isinstance(team, str) and team != {"by_segment": True}:
            raise RuleConfigError(f"{rid}: team must be a team name or {{'by_segment': true}}")
        check_cond(rule.get("when"), rid)
        check_choice_list(rule.get("priority"), f"{rid}.priority")
        for p in rule["priority"]:
            if p["value"] not in cfg["sla_days"]:
                raise RuleConfigError(f"{rid}: priority {p['value']} has no SLA")
        if "reason" not in rule:
            raise RuleConfigError(f"{rid}: every rule needs a human-readable reason template")
    if "when" in cfg["rules"][-1]:
        # Guarantees "exactly one stage per lead": something always matches.
        raise RuleConfigError("the last rule must be a catch-all (no 'when')")
    check_choice_list(cfg["contact_policy"], "contact_policy")


def load_rules(path: Path) -> Dict[str, Any]:
    with open(path, encoding="utf-8") as fh:
        cfg = json.load(fh)
    validate(cfg)
    cfg["_hash"] = rules_hash({k: v for k, v in cfg.items() if not k.startswith("_")})
    cfg["_path"] = str(path)
    return cfg
