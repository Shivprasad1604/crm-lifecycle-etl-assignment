"""Classify and route: one stage, one team, one priority, one reason per lead.

All rules are evaluated (not just until the first hit) so that:
  * the first match owns the lead (precedence = order in the rulebook);
  * a later match on a rule flagged ``cc_when_shadowed`` makes its team a "cc team"
    that is told but does not act (for example Renewals is cc'd when Service owns
    a customer in its renewal window); other later matches are just "shadowed";
  * the full trace is stored, so `explain <lead_id>` can answer
    "why is this lead here and not there?".
"""
from __future__ import annotations

import datetime as dt
import logging
from collections import Counter, defaultdict
from typing import Any, Dict, List

from .engine import choose, evaluate, render
from .facts import build_facts
from .transform import CleanData

log = logging.getLogger("crm_etl.lifecycle")


def _team(rule: dict, facts: Dict[str, Any], cfg: Dict[str, Any]) -> str:
    if isinstance(rule["team"], dict):
        return cfg["segment_teams"][facts["segment"]]
    return rule["team"]


def route_lead(lead: dict, facts: Dict[str, Any], as_of: dt.date, cfg: Dict[str, Any]) -> Dict[str, Any]:
    params = cfg["params"]
    trace: List[Dict[str, Any]] = []
    winner = None
    cc: List[str] = []
    for rule in cfg["rules"]:
        ok, why = evaluate(rule.get("when"), facts, params)
        team = _team(rule, facts, cfg) if ok else None
        if not ok:
            outcome = "no"
        elif winner is None:
            outcome = "OWNER"
            winner = (rule, team)
        elif rule.get("cc_when_shadowed") and team != winner[1]:
            # A lower-precedence team with a real stake is told, but does not act.
            outcome = "cc"
            if team not in cc:
                cc.append(team)
        else:
            outcome = "shadowed"
        trace.append({"rule_id": rule["id"], "stage": rule["stage"], "matched": ok,
                      "outcome": outcome, "team": team, "why": why})
    rule, team = winner  # the rulebook ends with a catch-all, so winner is never None
    priority = choose(rule["priority"], facts, params)["value"]
    policy = choose(cfg["contact_policy"], facts, params)
    value = facts["ltv"] if facts["is_customer"] else (facts["open_opp_amount"] or 0.0)
    return {
        "lead_id": lead["lead_id"],
        "stage": rule["stage"],
        "stage_group": cfg["stages"][rule["stage"]]["group"],
        "team": team,
        "priority": priority,
        "respond_by": str(as_of + dt.timedelta(days=cfg["sla_days"][priority])),
        "rule_id": rule["id"],
        "reason": render(rule["reason"], facts, params),
        "cc_teams": cc,
        "contact_policy": policy["value"],
        "contact_policy_reason": policy.get("why", ""),
        "score": facts["score"],
        "score_breakdown": facts["_score_breakdown"],
        "segment": facts["segment"],
        "funnel_depth": facts["funnel_depth"],
        "value": value,
        "ltv": facts["ltv"],
        "days_to_contract_end": facts["days_to_contract_end"],
        "trace": trace,
        "facts": {k: v for k, v in facts.items() if not k.startswith("_")},
    }


def classify_all(data: CleanData, as_of: dt.date, cfg: Dict[str, Any]) -> List[Dict[str, Any]]:
    by_lead: Dict[str, Dict[str, list]] = defaultdict(lambda: defaultdict(list))
    for name in ("activities", "opportunities", "orders", "tickets"):
        for rec in getattr(data, name):
            by_lead[rec["lead_id"]][name].append(rec)

    results = []
    for lid in sorted(data.leads):
        lead = data.leads[lid]
        if lead["created_date"] > as_of:  # did not exist yet on this date (time machine)
            continue
        kids = by_lead[lid]
        facts = build_facts(lead, kids["activities"], kids["opportunities"], kids["orders"],
                            kids["tickets"], as_of, data.extract_date, cfg)
        results.append(route_lead(lead, facts, as_of, cfg))

    by_team = Counter(r["team"] for r in results)
    log.info("classify  as_of=%s rules=%s leads routed=%d", as_of, cfg["version"], len(results))
    for team in cfg["teams"]:
        log.info("classify    %-32s %d", team, by_team.get(team, 0))
    return results
