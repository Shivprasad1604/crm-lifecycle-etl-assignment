"""Quality gates, run INSIDE the load transaction (write-audit-publish).

FAIL  -> the transaction is rolled back, nothing is published, queues are not
         rewritten, the run exits non-zero. Yesterday's data stays in place.
WARN  -> published, but surfaced in the log, run_log and the Control Tower.
"""
from __future__ import annotations

import sqlite3
from typing import Any, Dict, List

# Circuit breaker: if more than this share of a source is quarantined, the
# extract is probably broken (wrong file, new date format...), not the data.
MAX_REJECT_RATE = 0.20
# Drift alarm: a stage whose size moves this much since the previous snapshot.
DRIFT_RATIO = 0.5
DRIFT_MIN_LEADS = 10


def _one(conn: sqlite3.Connection, sql: str, *args: Any) -> Any:
    return conn.execute(sql, args).fetchone()[0]


def run_audits(conn: sqlite3.Connection, counts: Dict[str, Dict[str, int]], as_of: str,
               rule_version: str, teams: List[str], entity_refresh: bool) -> List[Dict[str, str]]:
    results: List[Dict[str, str]] = []

    def check(name: str, ok: bool, detail: str, level: str = "FAIL") -> None:
        results.append({"check": name, "status": "PASS" if ok else level, "detail": detail})

    if entity_refresh:
        # 1. Conservation: every raw row is clean, quarantined or merged.
        for src, c in counts.items():
            accounted = c["clean"] + c["quarantined"] + c.get("merged_duplicates", 0)
            check(f"conservation:{src}", accounted == c["raw"],
                  f"raw={c['raw']} clean={c['clean']} quarantined={c['quarantined']}"
                  + (f" merged={c['merged_duplicates']}" if "merged_duplicates" in c else ""))
        # 2. Circuit breaker on quarantine rate.
        for src, c in counts.items():
            rate = c["quarantined"] / c["raw"] if c["raw"] else 0.0
            check(f"reject_rate:{src}", rate <= MAX_REJECT_RATE,
                  f"{rate:.1%} quarantined (limit {MAX_REJECT_RATE:.0%})")
        # 3. Referential integrity in clean tables.
        for tbl in ("fct_activity", "fct_opportunity", "fct_order", "fct_ticket"):
            n = _one(conn, f"SELECT COUNT(*) FROM {tbl} t LEFT JOIN dim_lead d USING (lead_id) "
                           f"WHERE d.lead_id IS NULL")
            check(f"orphans:{tbl}", n == 0, f"{n} rows without a lead")
        # 4. Uniqueness of the person key after de-duplication.
        n = _one(conn, "SELECT COUNT(*) FROM (SELECT email FROM dim_lead WHERE email IS NOT NULL "
                       "GROUP BY email HAVING COUNT(*) > 1)")
        check("unique_email", n == 0, f"{n} emails on more than one golden lead")

    # 5. Exactly one routing row per lead that existed on as_of.
    leads = _one(conn, "SELECT COUNT(*) FROM dim_lead WHERE created_date <= ?", as_of)
    routed = _one(conn, "SELECT COUNT(*) FROM lead_lifecycle WHERE as_of_date=? AND rule_version=?",
                  as_of, rule_version)
    check("one_route_per_lead", leads == routed, f"leads={leads} routed={routed}")
    # 6. Only known teams.
    placeholders = ",".join("?" * len(teams))
    n = _one(conn, f"SELECT COUNT(*) FROM lead_lifecycle WHERE as_of_date=? AND rule_version=? "
                   f"AND team NOT IN ({placeholders})", as_of, rule_version, *teams)
    check("known_teams", n == 0, f"{n} rows routed to an unknown team")
    # 7. Customers never sit in a prospect stage; prospects never in a customer stage.
    n = _one(conn, "SELECT COUNT(*) FROM lead_lifecycle WHERE as_of_date=? AND rule_version=? "
                   "AND ((funnel_depth = 5) <> (stage_group = 'Customer'))", as_of, rule_version)
    check("customer_stage_consistency", n == 0, f"{n} leads whose stage group contradicts their orders")
    # 8. Nobody with an open critical ticket is marketable.
    n = _one(conn, "SELECT COUNT(*) FROM lead_lifecycle WHERE as_of_date=? AND rule_version=? "
                   "AND json_extract(facts_json,'$.critical_ticket_count') > 0 "
                   "AND contact_policy <> 'DO_NOT_MARKET'", as_of, rule_version)
    check("escalations_suppressed", n == 0, f"{n} leads with critical tickets still marketable")

    # 9. Drift vs the previous snapshot of the same rulebook (WARN only).
    prev = conn.execute("SELECT MAX(as_of_date) FROM lead_lifecycle WHERE rule_version=? AND as_of_date<?",
                        (rule_version, as_of)).fetchone()[0]
    if prev:
        rows = conn.execute(
            "SELECT stage, SUM(as_of_date=?) AS now, SUM(as_of_date=?) AS before FROM lead_lifecycle "
            "WHERE rule_version=? AND as_of_date IN (?,?) GROUP BY stage",
            (as_of, prev, rule_version, as_of, prev)).fetchall()
        drifted = [f"{s}: {b}->{n}" for s, n, b in rows
                   if max(n, b) >= DRIFT_MIN_LEADS and abs(n - b) / max(b, 1) > DRIFT_RATIO]
        check("stage_drift", not drifted,
              f"vs {prev}: " + ("; ".join(drifted) if drifted else "all stages within ±50%"), level="WARN")
    return results
