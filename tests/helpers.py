"""Shared builders so each test states only what matters to it."""
import datetime as dt
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from crm_etl.config import load_rules  # noqa: E402
from crm_etl.facts import build_facts  # noqa: E402
from crm_etl.lifecycle import route_lead  # noqa: E402

TODAY = dt.date(2026, 11, 16)
RULES_V1 = ROOT / "config" / "rules_v1.json"
CFG = load_rules(RULES_V1)


def d(days_ago: int) -> dt.date:
    """A date relative to TODAY: d(10) = 10 days ago, d(-10) = in 10 days."""
    return TODAY - dt.timedelta(days=days_ago)


def lead(**kw):
    base = {"lead_id": "L1", "first_name": "A", "last_name": "B", "email": "a@x.com", "phone": None,
            "company": "X", "company_size": 50, "industry": "Retail", "country_code": "IN",
            "source": "Website", "lead_status": "New", "created_date": d(20), "owner": None,
            "merged_from": [], "match_key": "email:a@x.com"}
    base.update(kw)
    return base


def act(t: str, days_ago: int):
    return {"activity_type": t, "activity_date": d(days_ago)}


def opp(stage: str, amount: float = 20000, close_in: int = 40):
    return {"stage": stage, "amount": amount, "close_date": d(-close_in),
            "is_open": stage in ("Qualification", "Proposal", "Negotiation")}


def order(days_ago: int, amount: float = 12000, ends_in: int = None):
    start = d(days_ago)
    end = start + dt.timedelta(days=365) if ends_in is None else d(-ends_in)
    return {"order_date": start, "amount": amount, "contract_end_date": end}


def ticket(status: str = "Open", severity: str = "High", days_ago: int = 3):
    return {"ticket_id": "T1", "opened_date": d(days_ago), "status": status, "severity": severity,
            "is_open": status != "Closed"}


def route(l=None, acts=(), opps=(), orders=(), tickets=(), cfg=CFG, as_of=TODAY):
    l = l or lead()
    facts = build_facts(l, list(acts), list(opps), list(orders), list(tickets), as_of, TODAY, cfg)
    return route_lead(l, facts, as_of, cfg)
