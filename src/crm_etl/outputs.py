"""File outputs, written only AFTER the warehouse commit (so files never get ahead of the DB).

Every file is written to a temp name and atomically renamed, so a reader never
sees half a queue. Re-running overwrites the same files: idempotent.
"""
from __future__ import annotations

import csv
import json
import logging
import os
import re
import sqlite3
from pathlib import Path
from typing import Any, Dict, Iterable, List

log = logging.getLogger("crm_etl.outputs")

QUEUE_COLUMNS = ["queue_rank", "priority", "respond_by", "lead_id", "first_name", "last_name", "company",
                 "email", "phone", "country_code", "segment", "stage", "reason", "score", "value",
                 "days_to_contract_end", "cc_teams", "contact_policy", "current_owner", "rule_id"]


def slug(team: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", team.lower()).strip("_")


def write_csv(path: Path, columns: List[str], rows: Iterable[Dict[str, Any]]) -> int:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    n = 0
    with open(tmp, "w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=columns, extrasaction="ignore")
        w.writeheader()
        for row in rows:
            w.writerow(row)
            n += 1
    os.replace(tmp, path)
    return n


def _rows(conn: sqlite3.Connection, sql: str, *args: Any) -> List[Dict[str, Any]]:
    return [dict(r) for r in conn.execute(sql, args).fetchall()]


def write_team_queues(conn: sqlite3.Connection, as_of: str, version: str, teams: List[str],
                      out_dir: Path) -> Dict[str, int]:
    """One CSV per team (header-only when empty, so every team always gets its file)."""
    sizes = {}
    for team in teams:
        rows = _rows(conn, """
            SELECT l.priority, l.respond_by, l.lead_id, d.first_name, d.last_name, d.company, d.email,
                   d.phone, d.country_code, l.segment, l.stage, l.reason, l.score, l.value,
                   l.days_to_contract_end, l.cc_teams, l.contact_policy, d.owner AS current_owner, l.rule_id
            FROM lead_lifecycle l JOIN dim_lead d USING (lead_id)
            WHERE l.as_of_date=? AND l.rule_version=? AND l.team=?
            ORDER BY l.priority, l.respond_by,
                     COALESCE(l.days_to_contract_end, 100000),            -- soonest deadline first
                     COALESCE(json_extract(l.facts_json, '$.days_to_close'), 100000),
                     l.value DESC, l.score DESC, l.lead_id""", as_of, version, team)
        for i, r in enumerate(rows, 1):
            r["queue_rank"] = i
            r["cc_teams"] = "; ".join(json.loads(r["cc_teams"]))
        sizes[team] = write_csv(out_dir / "queues" / f"queue_{slug(team)}.csv", QUEUE_COLUMNS, rows)
        log.info("output    queue %-32s rows=%d", team, sizes[team])
    return sizes


def write_dq_files(conn: sqlite3.Connection, extract_date: str, out_dir: Path) -> None:
    rejects = _rows(conn, "SELECT source_file, source_row, record_id, lead_id, reason_code, reason_detail, "
                          "raw_record FROM dq_rejects WHERE extract_date=? ORDER BY source_file, source_row",
                    extract_date)
    n = write_csv(out_dir / "rejects.csv", list(rejects[0].keys()) if rejects else
                  ["source_file", "source_row", "record_id", "lead_id", "reason_code", "reason_detail",
                   "raw_record"], rejects)
    log.info("output    rejects.csv rows=%d", n)
    merges = _rows(conn, "SELECT master_lead_id, merged_lead_id, match_key, master_created, merged_created, "
                         "fields_taken_from_merged FROM dq_merges WHERE extract_date=? ORDER BY master_lead_id",
                   extract_date)
    write_csv(out_dir / "merged_duplicates.csv",
              ["master_lead_id", "merged_lead_id", "match_key", "master_created", "merged_created",
               "fields_taken_from_merged"], merges)
    issues = _rows(conn, "SELECT source_file, record_id, field, issue_code, severity, original_value, "
                         "cleaned_value FROM dq_issues WHERE extract_date=? ORDER BY source_file, record_id",
                   extract_date)
    write_csv(out_dir / "dq_issues.csv",
              ["source_file", "record_id", "field", "issue_code", "severity", "original_value",
               "cleaned_value"], issues)


def write_suppression_list(conn: sqlite3.Connection, as_of: str, version: str, out_dir: Path) -> int:
    rows = _rows(conn, """
        SELECT l.lead_id, d.email, l.contact_policy, l.team AS owning_team, l.stage, l.reason
        FROM lead_lifecycle l JOIN dim_lead d USING (lead_id)
        WHERE l.as_of_date=? AND l.rule_version=? AND l.contact_policy <> 'OK'
        ORDER BY l.contact_policy, l.lead_id""", as_of, version)
    return write_csv(out_dir / "suppression_list.csv",
                     ["lead_id", "email", "contact_policy", "owning_team", "stage", "reason"], rows)


def write_whatif(conn: sqlite3.Connection, as_of: str, base: str, cand: str, out_dir: Path) -> List[dict]:
    rows = _rows(conn, """
        SELECT b.lead_id, b.score, b.stage AS stage_before, c.stage AS stage_after,
               b.team AS team_before, c.team AS team_after, b.priority AS priority_before,
               c.priority AS priority_after, c.reason AS reason_after
        FROM lead_lifecycle b JOIN lead_lifecycle c
          ON c.lead_id = b.lead_id AND c.as_of_date = b.as_of_date
        WHERE b.as_of_date=? AND b.rule_version=? AND c.rule_version=?
          AND (b.stage <> c.stage OR b.team <> c.team OR b.priority <> c.priority)
        ORDER BY b.score DESC, b.lead_id""", as_of, base, cand)
    write_csv(out_dir / f"whatif_{base}_vs_{cand}.csv", list(rows[0].keys()) if rows else
              ["lead_id", "score", "stage_before", "stage_after", "team_before", "team_after",
               "priority_before", "priority_after", "reason_after"], rows)
    return rows


def write_json(path: Path, payload: Any) -> None:
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(payload, indent=2, default=str), encoding="utf-8")
    os.replace(tmp, path)
