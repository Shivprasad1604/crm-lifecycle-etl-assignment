"""Facts: everything the rulebook is allowed to look at, computed per lead as of a date.

Rules never touch raw tables; they only see these named facts. That keeps the
rulebook readable, lets ``config.validate`` reject typos, and makes the
decision trace explain itself ("score >= 60 (actual: 42)").

``as_of`` makes the facts time-travel safe: a record dated after ``as_of`` is
invisible. When ``as_of`` is earlier than the extract date (the backfill or
"time machine"), opportunities and tickets that only carry their current state
are reconstructed with stated, documented approximations (see
docs/decisions.md):
  * a Closed opportunity whose close_date is after ``as_of`` was still open
    then, if it is within ``OPP_CYCLE_DAYS`` of closing;
  * a Closed ticket counts as open for ``TICKET_RESOLUTION_DAYS`` after it opened.
"""
from __future__ import annotations

import datetime as dt
from typing import Any, Dict, List, Optional

from .scoring import score_activities

OPP_CYCLE_DAYS = 90
TICKET_RESOLUTION_DAYS = 7
OPP_STAGE_RANK = {"Qualification": 1, "Proposal": 2, "Negotiation": 3}

FACT_NAMES = {
    "is_customer", "ltv", "order_count", "first_order_date", "days_since_first_order",
    "latest_contract_end", "days_to_contract_end", "days_lapsed",
    "open_ticket_count", "critical_ticket_count", "critical_ticket_summary",
    "open_opp_count", "open_opp_stage", "open_opp_amount", "days_to_close", "next_close_date",
    "won_opp_count", "lost_opp_count", "is_lost", "days_since_lost", "lost_basis",
    "score", "days_since_last_activity", "days_since_last_touch", "days_since_demo_request",
    "days_since_created", "lead_status", "source", "company_size", "segment", "funnel_depth",
}


def _money(x: Optional[float]) -> str:
    return "n/a" if x is None else "${:,.0f}".format(x)


def build_facts(lead: dict, acts: List[dict], opps: List[dict], orders: List[dict],
                tickets: List[dict], as_of: dt.date, extract_date: dt.date,
                cfg: Dict[str, Any]) -> Dict[str, Any]:
    p = cfg["params"]
    reconstruct = as_of < extract_date

    acts = [a for a in acts if a["activity_date"] <= as_of]
    orders = sorted((o for o in orders if o["order_date"] <= as_of), key=lambda o: o["order_date"])

    open_tickets = []
    for t in tickets:
        if t["opened_date"] > as_of:
            continue
        is_open = t["is_open"] or (reconstruct and (as_of - t["opened_date"]).days < TICKET_RESOLUTION_DAYS)
        if is_open:
            open_tickets.append(t)
    critical = [t for t in open_tickets if t["severity"] == "High" or t["status"] == "Escalated"]

    open_opps, won, lost = [], [], []
    for o in opps:
        if o["is_open"]:
            open_opps.append(o)
        elif o["close_date"] <= as_of:
            (won if o["stage"] == "Closed Won" else lost).append(o)
        elif reconstruct and (o["close_date"] - as_of).days <= OPP_CYCLE_DAYS:
            open_opps.append(dict(o, stage="Proposal", is_open=True))  # stage then is unknown

    f: Dict[str, Any] = {k: None for k in FACT_NAMES}
    f["lead_status"] = lead["lead_status"]
    f["source"] = lead["source"]
    f["company_size"] = lead["company_size"]
    f["days_since_created"] = (as_of - lead["created_date"]).days

    # ---- customer facts
    f["is_customer"] = bool(orders)
    f["order_count"] = len(orders)
    f["ltv"] = sum(o["amount"] for o in orders)
    if orders:
        f["first_order_date"] = str(orders[0]["order_date"])
        f["days_since_first_order"] = (as_of - orders[0]["order_date"]).days
        end = max(o["contract_end_date"] for o in orders)
        f["latest_contract_end"] = str(end)
        f["days_to_contract_end"] = (end - as_of).days
        f["days_lapsed"] = max(0, (as_of - end).days)

    # ---- tickets
    f["open_ticket_count"] = len(open_tickets)
    f["critical_ticket_count"] = len(critical)
    f["critical_ticket_summary"] = ", ".join(
        f"{t['ticket_id']} {t['status']}/{t['severity']} since {t['opened_date']}" for t in critical) or None

    # ---- opportunities
    f["open_opp_count"] = len(open_opps)
    f["won_opp_count"], f["lost_opp_count"] = len(won), len(lost)
    if open_opps:
        best = max(open_opps, key=lambda o: (OPP_STAGE_RANK.get(o["stage"], 0), o["amount"]))
        f["open_opp_stage"] = best["stage"]
        f["open_opp_amount"] = sum(o["amount"] for o in open_opps)
        nxt = min(o["close_date"] for o in open_opps)
        f["next_close_date"] = str(nxt)
        f["days_to_close"] = (nxt - as_of).days

    # ---- activity / engagement
    f["score"], breakdown = score_activities(acts, as_of, cfg["scoring"])
    last_act = max((a["activity_date"] for a in acts), default=None)
    f["days_since_last_activity"] = None if last_act is None else (as_of - last_act).days
    last_touch = max(d for d in (last_act, lead["created_date"]) if d is not None)
    f["days_since_last_touch"] = (as_of - last_touch).days
    demos = [a["activity_date"] for a in acts if a["activity_type"] == "demo_request"]
    f["days_since_demo_request"] = (as_of - max(demos)).days if demos else None

    # ---- lost
    lost_opp_only = bool(lost) and not won and not open_opps
    f["is_lost"] = lead["lead_status"] == "Lost" or lost_opp_only
    if f["is_lost"]:
        if lost:
            last_lost = max(o["close_date"] for o in lost)
            f["lost_basis"] = f"opportunity closed lost on {last_lost}"
        else:
            last_lost = last_touch
            f["lost_basis"] = f"status Lost, last touch {last_touch}"
        f["days_since_lost"] = (as_of - last_lost).days

    # ---- segment: size first, deal size as a fallback signal
    if (lead["company_size"] or 0) >= p["enterprise_min_employees"] or \
            (f["open_opp_amount"] or 0) >= p["enterprise_min_deal"]:
        f["segment"] = "Enterprise"
    elif lead["company_size"] is not None:
        f["segment"] = "SMB"
    else:
        f["segment"] = "Unknown"

    # ---- deepest funnel stage the evidence proves was ever reached (for analytics)
    if orders:
        depth = 5
    elif opps and any(o["is_open"] or o["close_date"] <= as_of for o in opps):
        depth = 4
    elif f["score"] >= p["sql_threshold"] or lead["lead_status"] in ("Qualified", "Converted"):
        depth = 3
    elif f["score"] >= p["mql_threshold"]:
        depth = 2
    else:
        depth = 1
    f["funnel_depth"] = depth

    # ---- display-only helpers used in reason templates (not usable in conditions)
    f["ltv_fmt"] = _money(f["ltv"]) if orders else "$0"
    f["open_opp_amount_fmt"] = _money(f["open_opp_amount"])
    f["demo_request_txt"] = "never" if f["days_since_demo_request"] is None \
        else f"{f['days_since_demo_request']} days ago"
    f["expansion_note"] = (f"Expansion signal: open {f['open_opp_stage']} opp worth "
                           f"{f['open_opp_amount_fmt']}." if open_opps else
                           (f"Expansion signal: engagement score {f['score']}."
                            if f["score"] >= p["sql_threshold"] else "Healthy; routine check-in."))
    f["_score_breakdown"] = breakdown
    return f
