"""Load: SQLite warehouse with write-audit-publish in a single transaction.

Idempotency comes from the table design, not from luck:
  * entity tables are fully replaced from the extract (same input, same rows);
  * dq_* tables are replaced for their extract_date partition;
  * lead_lifecycle is replaced for its (as_of_date, rule_version) partition.
Running the same command twice gives the same tables. run_log is the only
append-only table, on purpose: it records every attempt.
"""
from __future__ import annotations

import datetime as dt
import json
import logging
import sqlite3
from pathlib import Path
from typing import Any, Dict, List

from .audits import run_audits
from .transform import CleanData, reject_to_row

log = logging.getLogger("crm_etl.load")
SCHEMA = Path(__file__).resolve().parents[2] / "sql" / "schema.sql"


class AuditFailed(Exception):
    def __init__(self, failures: List[Dict[str, str]]):
        super().__init__("; ".join(f"{f['check']}: {f['detail']}" for f in failures))
        self.failures = failures


class RuleVersionConflict(Exception):
    """Same version label, different content: someone edited a published rulebook."""


def _now() -> str:
    return dt.datetime.now().isoformat(timespec="seconds")


def connect(db_path: Path) -> sqlite3.Connection:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path), isolation_level=None)  # we manage transactions
    conn.row_factory = sqlite3.Row
    conn.executescript(SCHEMA.read_text(encoding="utf-8"))
    return conn


def register_rules(conn: sqlite3.Connection, cfg: Dict[str, Any]) -> None:
    row = conn.execute("SELECT sha256 FROM rule_versions WHERE rule_version=?", (cfg["version"],)).fetchone()
    if row and row["sha256"] != cfg["_hash"]:
        raise RuleVersionConflict(
            f"rulebook {cfg['version']} was already used with different content "
            f"(stored {row['sha256'][:12]}, now {cfg['_hash'][:12]}). Published history must stay "
            f"reproducible: give the changed rulebook a new version instead of editing {cfg['version']}.")
    if not row:
        body = {k: v for k, v in cfg.items() if not k.startswith("_")}
        conn.execute("INSERT INTO rule_versions VALUES (?,?,?,?,?,?)",
                     (cfg["version"], cfg["_hash"], cfg.get("effective_from"), cfg.get("description"),
                      json.dumps(body, sort_keys=True), _now()))


def _d(x: Any) -> Any:
    return str(x) if isinstance(x, dt.date) else x


def _write_entities(conn: sqlite3.Connection, data: CleanData) -> None:
    ed = str(data.extract_date)
    for tbl in ("lead_id_map", "fct_activity", "fct_opportunity", "fct_order", "fct_ticket", "dim_lead"):
        conn.execute(f"DELETE FROM {tbl}")
    conn.executemany(
        "INSERT INTO dim_lead VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        [(l["lead_id"], l["first_name"], l["last_name"], l["email"], l["phone"], l["company"],
          l["company_size"], l["industry"], l["country_code"], l["source"], l["lead_status"],
          _d(l["created_date"]), l["owner"], ",".join(l["merged_from"]) or None, ed)
         for l in data.leads.values()])
    conn.executemany("INSERT INTO lead_id_map VALUES (?,?,?)",
                     [(src, master, data.leads[master]["match_key"]) for src, master in data.lead_map.items()])
    conn.executemany("INSERT INTO fct_activity VALUES (?,?,?,?,?)",
                     [(a["activity_id"], a["lead_id"], a["source_lead_id"], a["activity_type"],
                       _d(a["activity_date"])) for a in data.activities])
    conn.executemany("INSERT INTO fct_opportunity VALUES (?,?,?,?,?,?,?)",
                     [(o["opp_id"], o["lead_id"], o["source_lead_id"], o["stage"], int(o["is_open"]),
                       o["amount"], _d(o["close_date"])) for o in data.opportunities])
    conn.executemany("INSERT INTO fct_order VALUES (?,?,?,?,?,?)",
                     [(o["order_id"], o["lead_id"], o["source_lead_id"], _d(o["order_date"]), o["amount"],
                       _d(o["contract_end_date"])) for o in data.orders])
    conn.executemany("INSERT INTO fct_ticket VALUES (?,?,?,?,?,?,?)",
                     [(t["ticket_id"], t["lead_id"], t["source_lead_id"], _d(t["opened_date"]), t["status"],
                       t["severity"], int(t["is_open"])) for t in data.tickets])

    for tbl in ("dq_rejects", "dq_issues", "dq_merges"):
        conn.execute(f"DELETE FROM {tbl} WHERE extract_date=?", (ed,))
    conn.executemany("INSERT INTO dq_rejects VALUES (:extract_date,:source_file,:source_row,:record_id,"
                     ":lead_id,:reason_code,:reason_detail,:raw_record)",
                     [reject_to_row(r, data.extract_date) for r in data.rejects])
    conn.executemany("INSERT INTO dq_issues VALUES (?,?,?,?,?,?,?,?)",
                     [(ed, i.source_file, i.record_id, i.field, i.issue_code, i.severity, i.original_value,
                       i.cleaned_value) for i in data.issues])
    conn.executemany("INSERT INTO dq_merges VALUES (?,?,?,?,?,?,?)",
                     [(ed, m["master_lead_id"], m["merged_lead_id"], m["match_key"], m["master_created"],
                       m["merged_created"], m["fields_taken_from_merged"]) for m in data.merges])


def _write_lifecycle(conn: sqlite3.Connection, routes: List[Dict[str, Any]], as_of: dt.date,
                     version: str) -> None:
    conn.execute("DELETE FROM lead_lifecycle WHERE as_of_date=? AND rule_version=?", (str(as_of), version))
    conn.executemany(
        "INSERT INTO lead_lifecycle VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        [(str(as_of), version, r["lead_id"], r["stage"], r["stage_group"], r["team"], r["priority"],
          r["respond_by"], r["rule_id"], r["reason"], json.dumps(r["cc_teams"]), r["contact_policy"],
          r["score"], json.dumps(r["score_breakdown"]), r["segment"], r["funnel_depth"], r["value"],
          r["ltv"], r["days_to_contract_end"], json.dumps(r["trace"]),
          json.dumps(r["facts"], default=str)) for r in routes])


def publish(conn: sqlite3.Connection, data: CleanData, routes: List[Dict[str, Any]], as_of: dt.date,
            cfg: Dict[str, Any], mode: str) -> Dict[str, Any]:
    """Write everything in one transaction, audit it, then COMMIT or ROLLBACK."""
    # Entities are rebuilt from the same extract in every mode (cheap, deterministic),
    # so a backfill or what-if can never run against stale or missing dimensions.
    entity_refresh = True
    run_id = conn.execute(
        "INSERT INTO run_log (mode, extract_date, as_of_date, rule_version, started_at, status) "
        "VALUES (?,?,?,?,?, 'RUNNING')",
        (mode, str(data.extract_date), str(as_of), cfg["version"], _now())).lastrowid
    counts = dict(data.counts, routed={"leads": len(routes)})
    try:
        conn.execute("BEGIN IMMEDIATE")
        register_rules(conn, cfg)
        if entity_refresh:
            _write_entities(conn, data)
        _write_lifecycle(conn, routes, as_of, cfg["version"])
        audits = run_audits(conn, data.counts, str(as_of), cfg["version"], cfg["teams"], entity_refresh)
        failures = [a for a in audits if a["status"] == "FAIL"]
        if failures:
            raise AuditFailed(failures)
        conn.execute("COMMIT")
    except Exception as exc:
        conn.execute("ROLLBACK")
        audits_json = json.dumps(getattr(exc, "failures", []))
        conn.execute("UPDATE run_log SET status='FAILED', finished_at=?, counts_json=?, audits_json=?, "
                     "error=? WHERE run_id=?",
                     (_now(), json.dumps(counts), audits_json, str(exc), run_id))
        log.error("load      run %d FAILED, nothing published: %s", run_id, exc)
        raise
    conn.execute("UPDATE run_log SET status='PUBLISHED', finished_at=?, counts_json=?, audits_json=? "
                 "WHERE run_id=?", (_now(), json.dumps(counts), json.dumps(audits), run_id))
    for a in audits:
        level = logging.INFO if a["status"] == "PASS" else logging.WARNING
        log.log(level, "audit     %-4s %-30s %s", a["status"], a["check"], a["detail"])
    log.info("load      run %d PUBLISHED (%s, as_of=%s, rules=%s, lifecycle rows=%d)",
             run_id, mode, as_of, cfg["version"], len(routes))
    return {"run_id": run_id, "audits": audits, "counts": counts}
