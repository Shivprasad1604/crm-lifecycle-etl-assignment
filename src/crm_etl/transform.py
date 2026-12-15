"""Transform: validate, clean, quarantine, de-duplicate and re-attach children.

Conservation law, checked by the audits for every source file:

    raw rows = clean rows + quarantined rows (+ merged rows, for leads)

so nothing can disappear silently. Every fix that keeps a record is written to
``dq_issues``; every record we drop is written to ``dq_rejects`` with a reason.
"""
from __future__ import annotations

import datetime as dt
import json
import logging
from collections import defaultdict
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Tuple

from . import clean as C

log = logging.getLogger("crm_etl.transform")

LEAD_STATUSES = {s.lower(): s for s in
                 ["New", "Working", "Qualified", "Converted", "Lost", "Disqualified"]}
ACTIVITY_TYPES = {s: s for s in
                  ["web_visit", "email_open", "form_submit", "call", "meeting", "demo_request"]}
OPP_STAGES = {s.lower(): s for s in
              ["Qualification", "Proposal", "Negotiation", "Closed Won", "Closed Lost"]}
OPEN_OPP_STAGES = ("Qualification", "Proposal", "Negotiation")
TICKET_STATUSES = {s.lower(): s for s in ["Open", "Pending", "Escalated", "Closed"]}
SEVERITIES = {s.lower(): s for s in ["Low", "Medium", "High"]}

# Fields where, on a merge, the most recently created record wins (freshest
# information). Everything else, including source and created_date, comes from
# the oldest record (first-touch attribution).
FRESHEST_FIELDS = ("lead_status", "owner", "phone", "company_size", "industry",
                   "country_code", "company", "first_name", "last_name")


@dataclass
class Reject:
    source_file: str
    source_row: int
    record_id: Optional[str]
    lead_id: Optional[str]
    reason_code: str
    reason_detail: str
    raw: Dict[str, Any]


@dataclass
class Issue:
    source_file: str
    record_id: str
    field: str
    issue_code: str
    severity: str  # 'fix' (value changed), 'warn' (kept as is, looks wrong)
    original_value: Optional[str]
    cleaned_value: Optional[str]


@dataclass
class CleanData:
    extract_date: dt.date
    leads: Dict[str, dict]                    # master lead_id -> golden record
    lead_map: Dict[str, str]                  # any source lead_id -> master lead_id
    merges: List[dict]
    activities: List[dict]
    opportunities: List[dict]
    orders: List[dict]
    tickets: List[dict]
    rejects: List[Reject] = field(default_factory=list)
    issues: List[Issue] = field(default_factory=list)
    counts: Dict[str, Dict[str, int]] = field(default_factory=dict)


def _raw(row: dict) -> Dict[str, Any]:
    return {k: v for k, v in row.items() if not k.startswith("_")}


class _Collector:
    def __init__(self) -> None:
        self.rejects: List[Reject] = []
        self.issues: List[Issue] = []

    def reject(self, row: dict, id_col: str, reasons: List[Tuple[str, str]]) -> None:
        codes = "+".join(code for code, _ in reasons)
        detail = "; ".join(d for _, d in reasons)
        self.rejects.append(Reject(row["_file"], row["_row"], (row.get(id_col) or "").strip() or None,
                                   (row.get("lead_id") or "").strip() or None, codes, detail, _raw(row)))

    def issue(self, row: dict, id_col: str, fld: str, codes: List[str], original: Any,
              cleaned: Any) -> None:
        for code in codes:
            severity = "warn" if code in WARN_CODES else "fix"
            self.issues.append(Issue(row["_file"], (row.get(id_col) or "").strip(), fld, code, severity,
                                     None if original is None else str(original),
                                     None if cleaned is None else str(cleaned)))


WARN_CODES = {"phone_country_mismatch", "date_ambiguous", "country_missing", "missing",
              "phone_missing", "activity_before_lead_created", "non_standard_term",
              "converted_without_order", "customer_not_marked_converted", "industry_missing",
              "company_size_missing", "owner_missing"}


# ======================================================================= leads

def _clean_lead(row: dict, extract_date: dt.date, col: _Collector) -> Optional[dict]:
    lid = (row.get("lead_id") or "").strip()
    fatal: List[Tuple[str, str]] = []
    if not lid:
        fatal.append(("missing_id", "lead_id is blank"))

    country, c_iss = C.clean_country(row["country"])
    email, e_iss = C.clean_email(row["email"])
    phone, p_iss = C.clean_phone(row["phone"], country)
    company, _ = C.clean_text(row["company"])
    status, s_iss = C.clean_enum(row["lead_status"], LEAD_STATUSES)
    created, d_iss = C.parse_date(row["created_date"])
    first, f_iss = C.clean_name(row["first_name"])
    last, l_iss = C.clean_name(row["last_name"])
    size, z_iss = C.clean_int(row["company_size"])

    if created is None:
        fatal.append(("bad_created_date", f"created_date {row['created_date']!r} is not a date"))
    elif created > extract_date:
        fatal.append(("future_dated", f"created_date {created} is after the extract date {extract_date}"))
    if status is None:
        fatal.append(("invalid_status", f"lead_status {row['lead_status']!r} is not a known status"))
    if email is None and phone is None:
        if not row["email"].strip() and company is None:
            fatal.append(("anonymous_record",
                          "no email, no phone and no company: cannot identify or contact this person"))
        else:
            fatal.append(("no_valid_contact",
                          f"email {row['email']!r} is {e_iss[0].replace('email_', '')} and phone is "
                          f"{p_iss[0].replace('phone_', '')}: nobody can contact or match this lead"))
    if company and company.lower() in {"test", "test co", "test company", "asdf", "n/a"}:
        fatal.append(("test_record", f"company {company!r} looks like test data"))
    if fatal:
        col.reject(row, "lead_id", fatal)
        return None

    for fld, codes, orig, new in [
        ("email", e_iss, row["email"], email), ("phone", p_iss, row["phone"], phone),
        ("country", c_iss, row["country"], country), ("lead_status", s_iss, row["lead_status"], status),
        ("created_date", d_iss, row["created_date"], created), ("first_name", f_iss, row["first_name"], first),
        ("last_name", l_iss, row["last_name"], last),
        ("company_size", [f"company_size_{c}" if c == "missing" else c for c in z_iss],
         row["company_size"], size),
    ]:
        if codes:
            col.issue(row, "lead_id", fld, codes, orig, new)
    industry, _ = C.clean_text(row["industry"])
    owner, _ = C.clean_text(row["owner"])
    if industry is None:
        col.issue(row, "lead_id", "industry", ["industry_missing"], "", None)
    return {
        "lead_id": lid, "first_name": first, "last_name": last, "email": email, "phone": phone,
        "company": company, "company_size": size, "industry": industry,
        "country_code": country, "source": C.clean_text(row["source"])[0],
        "lead_status": status, "created_date": created, "owner": owner,
        "_file": row["_file"], "_row": row["_row"],
    }


def _match_key(lead: dict) -> str:
    if lead["email"]:
        return "email:" + lead["email"]
    # Fallback when there is no usable email: same person at the same company.
    return "name:{}|{}|{}".format((lead["first_name"] or "").lower(), (lead["last_name"] or "").lower(),
                                  (lead["company"] or "").lower())


def dedupe_leads(leads: List[dict]) -> Tuple[Dict[str, dict], Dict[str, str], List[dict]]:
    """Group by match key; oldest record survives; freshest non-null value wins per field."""
    groups: Dict[str, List[dict]] = defaultdict(list)
    for lead in leads:
        groups[_match_key(lead)].append(lead)
    masters: Dict[str, dict] = {}
    lead_map: Dict[str, str] = {}
    merges: List[dict] = []
    for key, group in groups.items():
        group.sort(key=lambda l: (l["created_date"], l["lead_id"]))
        survivor = dict(group[0])
        newest_first = list(reversed(group))
        for fld in FRESHEST_FIELDS:
            survivor[fld] = next((g[fld] for g in newest_first if g[fld] is not None), None)
        survivor["merged_from"] = [g["lead_id"] for g in group[1:]]
        survivor["match_key"] = key
        masters[survivor["lead_id"]] = survivor
        for g in group:
            lead_map[g["lead_id"]] = survivor["lead_id"]
            if g is not group[0]:
                filled = [f for f in FRESHEST_FIELDS
                          if group[0][f] is None and g[f] is not None and survivor[f] == g[f]]
                merges.append({"master_lead_id": survivor["lead_id"], "merged_lead_id": g["lead_id"],
                               "match_key": key, "master_created": str(group[0]["created_date"]),
                               "merged_created": str(g["created_date"]),
                               "fields_taken_from_merged": ",".join(filled)})
    return masters, lead_map, merges


# ==================================================================== children

def _clean_children(rows: List[dict], id_col: str, lead_map: Dict[str, str],
                    rejected_leads: Dict[str, str], col: _Collector,
                    cleaner: Callable[[dict], Tuple[Optional[dict], List[Tuple[str, str]]]]) -> List[dict]:
    out: List[dict] = []
    seen: Dict[str, Tuple[int, Tuple]] = {}
    for row in rows:
        rid = (row.get(id_col) or "").strip()
        src_lead = (row.get("lead_id") or "").strip()
        signature = tuple(sorted(_raw(row).items()))
        fatal: List[Tuple[str, str]] = []
        if not rid:
            fatal.append(("missing_id", f"{id_col} is blank"))
        elif rid in seen:
            first_row, first_sig = seen[rid]
            if first_sig == signature:
                fatal.append(("duplicate_record", f"exact copy of line {first_row}; kept the first"))
            else:
                fatal.append(("conflicting_duplicate_id",
                              f"{id_col} {rid} already used on line {first_row} with different values"))
        if not fatal:
            if src_lead in rejected_leads:
                fatal.append(("parent_lead_quarantined",
                              f"lead {src_lead} was quarantined ({rejected_leads[src_lead]})"))
            elif src_lead not in lead_map:
                fatal.append(("orphan_lead_id", f"lead_id {src_lead!r} does not exist in leads.csv"))
        record, field_fatal = (None, [])
        if not fatal:
            record, field_fatal = cleaner(row)
            fatal.extend(field_fatal)
        if fatal:
            col.reject(row, id_col, fatal)
        else:
            seen[rid] = (row["_row"], signature)
            record[id_col] = rid
            record["source_lead_id"] = src_lead
            record["lead_id"] = lead_map[src_lead]
            if record["lead_id"] != src_lead:
                col.issue(row, id_col, "lead_id", ["lead_id_remapped_to_master"], src_lead, record["lead_id"])
            out.append(record)
        if rid and rid not in seen:
            seen[rid] = (row["_row"], signature)
    return out


def _date(row: dict, fld: str, col: _Collector, id_col: str, extract_date: dt.date,
          allow_future: bool, fatal: List[Tuple[str, str]]) -> Optional[dt.date]:
    value, issues = C.parse_date(row[fld])
    if value is None:
        fatal.append(("bad_date", f"{fld} {row[fld]!r} is not a date"))
        return None
    if not allow_future and value > extract_date:
        fatal.append(("future_dated", f"{fld} {value} is after the extract date {extract_date}"))
        return None
    if issues:
        col.issue(row, id_col, fld, issues, row[fld], value)
    return value


def _amount(row: dict, col: _Collector, id_col: str, fatal: List[Tuple[str, str]]) -> Optional[float]:
    value, issues = C.clean_amount(row["amount"])
    if value is None:
        fatal.append((issues[0], f"amount {row['amount']!r} is not a positive number"))
        return None
    if issues:
        col.issue(row, id_col, "amount", issues, row["amount"], value)
    return value


def _enum(row: dict, fld: str, allowed: dict, col: _Collector, id_col: str,
          fatal: List[Tuple[str, str]]) -> Optional[str]:
    value, issues = C.clean_enum(row[fld], allowed)
    if value is None:
        fatal.append((f"invalid_{fld}", f"{fld} {row[fld]!r} is not one of {sorted(set(allowed.values()))}"))
        return None
    if issues:
        col.issue(row, id_col, fld, issues, row[fld], value)
    return value


def transform(raw: Dict[str, List[dict]], extract_date: dt.date) -> CleanData:
    col = _Collector()
    counts: Dict[str, Dict[str, int]] = {}

    # ---- leads: clean -> quarantine -> dedupe
    clean_leads = [l for l in (_clean_lead(r, extract_date, col) for r in raw["leads"]) if l]
    rejected_leads = {r.record_id: r.reason_code for r in col.rejects if r.source_file == "leads.csv"}
    masters, lead_map, merges = dedupe_leads(clean_leads)
    counts["leads"] = {"raw": len(raw["leads"]), "quarantined": len(rejected_leads),
                       "merged_duplicates": len(merges), "clean": len(masters)}
    log.info("transform leads.csv          raw=%d quarantined=%d merged=%d -> golden=%d",
             len(raw["leads"]), len(rejected_leads), len(merges), len(masters))

    # ---- children
    def activity(row):
        fatal: List[Tuple[str, str]] = []
        t = _enum(row, "activity_type", ACTIVITY_TYPES, col, "activity_id", fatal)
        d = _date(row, "activity_date", col, "activity_id", extract_date, False, fatal)
        return {"activity_type": t, "activity_date": d}, fatal

    def opportunity(row):
        fatal: List[Tuple[str, str]] = []
        stage = _enum(row, "stage", OPP_STAGES, col, "opp_id", fatal)
        amount = _amount(row, col, "opp_id", fatal)
        close = _date(row, "close_date", col, "opp_id", extract_date, True, fatal)
        if stage and close and stage.startswith("Closed") and close > extract_date:
            fatal.append(("closed_in_future", f"{stage} with close_date {close} after extract date"))
        return {"stage": stage, "amount": amount, "close_date": close,
                "is_open": stage in OPEN_OPP_STAGES}, fatal

    def order(row):
        fatal: List[Tuple[str, str]] = []
        amount = _amount(row, col, "order_id", fatal)
        start = _date(row, "order_date", col, "order_id", extract_date, False, fatal)
        end = _date(row, "contract_end_date", col, "order_id", extract_date, True, fatal)
        if start and end and end <= start:
            fatal.append(("contract_end_before_start", f"contract_end_date {end} <= order_date {start}"))
        elif start and end and abs((end - start).days - 365) > 1:
            col.issue(row, "order_id", "contract_end_date", ["non_standard_term"], str(start),
                      f"{(end - start).days} days")
        return {"order_date": start, "amount": amount, "contract_end_date": end}, fatal

    def ticket(row):
        fatal: List[Tuple[str, str]] = []
        opened = _date(row, "opened_date", col, "ticket_id", extract_date, False, fatal)
        status = _enum(row, "status", TICKET_STATUSES, col, "ticket_id", fatal)
        sev = _enum(row, "severity", SEVERITIES, col, "ticket_id", fatal)
        return {"opened_date": opened, "status": status, "severity": sev,
                "is_open": status != "Closed"}, fatal

    children = {}
    for name, id_col, fn in [("activities", "activity_id", activity),
                             ("opportunities", "opp_id", opportunity),
                             ("orders", "order_id", order), ("tickets", "ticket_id", ticket)]:
        before = len(col.rejects)
        children[name] = _clean_children(raw[name], id_col, lead_map, rejected_leads, col, fn)
        q = len(col.rejects) - before
        counts[name] = {"raw": len(raw[name]), "quarantined": q, "clean": len(children[name])}
        log.info("transform %-18s raw=%d quarantined=%d -> clean=%d",
                 name + ".csv", len(raw[name]), q, len(children[name]))

    # ---- cross-record consistency warnings (kept, but visible)
    for a in children["activities"]:
        lead = masters[a["lead_id"]]
        if a["activity_date"] < lead["created_date"]:
            col.issues.append(Issue("activities.csv", a["activity_id"], "activity_date",
                                    "activity_before_lead_created", "warn", str(a["activity_date"]),
                                    f"lead created {lead['created_date']}"))
    customers = {o["lead_id"] for o in children["orders"]}
    for lid, lead in masters.items():
        if lead["lead_status"] == "Converted" and lid not in customers:
            col.issues.append(Issue("leads.csv", lid, "lead_status", "converted_without_order", "warn",
                                    "Converted", "no order on file"))
        if lid in customers and lead["lead_status"] != "Converted":
            col.issues.append(Issue("leads.csv", lid, "lead_status", "customer_not_marked_converted",
                                    "warn", lead["lead_status"], "has orders"))

    log.info("transform data-quality fixes/warnings logged=%d, rejects=%d", len(col.issues), len(col.rejects))
    return CleanData(extract_date, masters, lead_map, merges, children["activities"],
                     children["opportunities"], children["orders"], children["tickets"],
                     col.rejects, col.issues, counts)


def reject_to_row(r: Reject, extract_date: dt.date) -> Dict[str, Any]:
    return {"extract_date": str(extract_date), "source_file": r.source_file, "source_row": r.source_row,
            "record_id": r.record_id, "lead_id": r.lead_id, "reason_code": r.reason_code,
            "reason_detail": r.reason_detail, "raw_record": json.dumps(r.raw, ensure_ascii=False)}
