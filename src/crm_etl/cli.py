"""Command line entry point.  Run `python pipeline.py --help`.

    run        nightly run: extract -> transform -> classify -> load+audit -> queues -> report
    backfill   time machine: daily lifecycle snapshots for a date range
    whatif     run a candidate rulebook side by side and diff it against the live one
    explain    print the decision trace and stage journey for one lead
    analytics  run sql/analytics.sql and write the results back into the file
    report     rebuild output/control_tower.html
    all        run + backfill + whatif + analytics + report (the full demo)

"Today" is always a parameter (--as-of); the system clock is never read for business logic.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import logging
import re
import sqlite3
import sys
from pathlib import Path
from typing import List, Optional

from . import outputs
from .config import load_rules
from .extract import extract
from .lifecycle import classify_all
from .load import AuditFailed, RuleVersionConflict, connect, publish
from .transform import transform

ROOT = Path(__file__).resolve().parents[2]
log = logging.getLogger("crm_etl")


def _date(s: str) -> dt.date:
    return dt.date.fromisoformat(s)


def setup_logging(out_dir: Path, name: str, quiet: bool = False) -> None:
    (out_dir / "logs").mkdir(parents=True, exist_ok=True)
    fmt = logging.Formatter("%(asctime)s %(levelname)-7s %(message)s", "%H:%M:%S")
    root = logging.getLogger("crm_etl")
    root.handlers.clear()
    root.setLevel(logging.INFO)
    fh = logging.FileHandler(out_dir / "logs" / f"{name}.log", mode="w", encoding="utf-8")
    fh.setFormatter(fmt)
    root.addHandler(fh)
    if not quiet:
        sh = logging.StreamHandler(sys.stdout)
        sh.setFormatter(fmt)
        root.addHandler(sh)


# ------------------------------------------------------------------ commands

def cmd_run(a: argparse.Namespace) -> int:
    cfg = load_rules(Path(a.rules))
    out = Path(a.out)
    raw = extract(Path(a.raw))
    data = transform(raw, a.as_of)
    routes = classify_all(data, a.as_of, cfg)
    conn = connect(Path(a.db))
    try:
        result = publish(conn, data, routes, a.as_of, cfg, mode="nightly")
    except (AuditFailed, RuleVersionConflict) as exc:
        log.error("run aborted (%s); queues and report were NOT refreshed", type(exc).__name__)
        return 2
    sizes = outputs.write_team_queues(conn, str(a.as_of), cfg["version"], cfg["teams"], out)
    outputs.write_dq_files(conn, str(a.as_of), out)
    supp = outputs.write_suppression_list(conn, str(a.as_of), cfg["version"], out)
    outputs.write_json(out / "run_summary.json", {
        "as_of": str(a.as_of), "rule_version": cfg["version"], "rule_sha256": cfg["_hash"],
        "run_id": result["run_id"], "counts": result["counts"], "queue_sizes": sizes,
        "suppressed_contacts": supp, "audits": result["audits"]})
    log.info("output    suppression_list.csv rows=%d, run_summary.json written", supp)
    if not a.no_report:
        _report(conn, out)
    return 0


def cmd_backfill(a: argparse.Namespace) -> int:
    cfg = load_rules(Path(a.rules))
    extract_date = a.extract_date or a.to
    data = transform(extract(Path(a.raw)), extract_date)
    conn = connect(Path(a.db))
    day = a.start
    n = 0
    while day <= a.to:
        routes = classify_all(data, day, cfg)
        publish(conn, data, routes, day, cfg, mode="backfill" if day != extract_date else "nightly")
        day += dt.timedelta(days=a.every)
        n += 1
    log.info("backfill  wrote %d snapshots %s..%s every %d day(s)", n, a.start, a.to, a.every)
    return 0


def cmd_whatif(a: argparse.Namespace) -> int:
    base = load_rules(Path(a.base))
    cand = load_rules(Path(a.candidate))
    data = transform(extract(Path(a.raw)), a.as_of)
    conn = connect(Path(a.db))
    have_base = conn.execute("SELECT COUNT(*) FROM lead_lifecycle WHERE as_of_date=? AND rule_version=?",
                             (str(a.as_of), base["version"])).fetchone()[0]
    if not have_base:
        publish(conn, data, classify_all(data, a.as_of, base), a.as_of, base, mode="whatif")
    publish(conn, data, classify_all(data, a.as_of, cand), a.as_of, cand, mode="whatif")
    moved = outputs.write_whatif(conn, str(a.as_of), base["version"], cand["version"], Path(a.out))
    log.info("whatif    %s -> %s: %d leads would change stage, team or priority",
             base["version"], cand["version"], len(moved))
    for m in moved:
        log.info("whatif      %s score=%-3s %s/%s/%s -> %s/%s/%s", m["lead_id"], m["score"], m["stage_before"],
                 m["team_before"], m["priority_before"], m["stage_after"], m["team_after"], m["priority_after"])
    return 0


def cmd_explain(a: argparse.Namespace) -> int:
    conn = connect(Path(a.db))
    lid = a.lead_id.strip().upper()
    master = conn.execute("SELECT master_lead_id FROM lead_id_map WHERE source_lead_id=?", (lid,)).fetchone()
    if master is None:
        rej = conn.execute("SELECT * FROM dq_rejects WHERE record_id=? ORDER BY extract_date DESC",
                           (lid,)).fetchone()
        if rej:
            print(f"{lid} was QUARANTINED from {rej['source_file']} line {rej['source_row']}: "
                  f"{rej['reason_code']} ({rej['reason_detail']})")
            return 0
        kids = conn.execute("SELECT source_file, record_id, reason_code, raw_record FROM dq_rejects "
                            "WHERE lead_id=? ORDER BY source_file, source_row", (lid,)).fetchall()
        if kids:
            print(f"{lid} is not in leads.csv, but {len(kids)} record(s) point to it and were quarantined:")
            for k in kids:
                print(f"   {k['source_file']:<18} {k['record_id']:<8} {k['reason_code']:<16} {k['raw_record']}")
            print("   -> fix at source: create the lead in the CRM or correct the lead_id on these records.")
            return 0
        print(f"{lid}: unknown lead id")
        return 1
    master = master[0]
    if master != lid:
        print(f"{lid} is a duplicate that was merged into {master}; explaining {master}.\n")
    if a.as_of:
        part = (str(a.as_of), a.rules_version or "v1")
    else:
        part = tuple(conn.execute("SELECT as_of_date, rule_version FROM v_current_run").fetchone())
    row = conn.execute("SELECT l.*, d.first_name, d.last_name, d.company, d.merged_from FROM lead_lifecycle l "
                       "JOIN dim_lead d USING (lead_id) WHERE as_of_date=? AND rule_version=? AND lead_id=?",
                       (*part, master)).fetchone()
    if row is None:
        print(f"no lifecycle row for {master} on {part}")
        return 1
    facts = json.loads(row["facts_json"])
    print(f"=== {master}  {row['first_name']} {row['last_name']} @ {row['company']}   "
          f"(as of {part[0]}, rulebook {part[1]})")
    if row["merged_from"]:
        print(f"    golden record, merged from duplicates: {row['merged_from']}")
    print(f"\n  STAGE    {row['stage']}\n  TEAM     {row['team']}\n  PRIORITY {row['priority']} "
          f"(respond by {row['respond_by']})\n  CONTACT  {row['contact_policy']}")
    print(f"  WHY      {row['reason']}")
    cc = json.loads(row["cc_teams"])
    if cc:
        print(f"  CC       {', '.join(cc)}  (also qualified, but lower precedence)")
    print(f"\n  score {row['score']}/100 = {json.loads(row['score_breakdown']) or 'no recent activity'}")
    print("\n  decision trace (first match owns the lead):")
    for t in json.loads(row["trace_json"]):
        mark = {"OWNER": ">>", "cc": "cc", "shadowed": "..", "no": "  "}[t["outcome"]]
        print(f"   {mark} {t['rule_id']} {t['stage']:<30} {'MATCH' if t['matched'] else 'no   '}  {t['why']}")
    print("\n  key facts:")
    for k in ("is_customer", "ltv", "latest_contract_end", "days_to_contract_end", "critical_ticket_count",
              "open_opp_stage", "open_opp_amount", "lead_status", "segment", "days_since_last_touch",
              "days_since_demo_request", "funnel_depth"):
        print(f"     {k:<26} {facts.get(k)}")
    journey = conn.execute("SELECT as_of_date, stage, team FROM lead_lifecycle WHERE lead_id=? AND rule_version=? "
                           "ORDER BY as_of_date", (master, part[1])).fetchall()
    if len(journey) > 1:
        print(f"\n  journey across {len(journey)} snapshots:")
        prev = None
        for j in journey:
            if j["stage"] != prev:
                print(f"     {j['as_of_date']}  {j['stage']:<30} -> {j['team']}")
                prev = j["stage"]
    return 0


def _format_table(cur: sqlite3.Cursor) -> str:
    cols = [d[0] for d in cur.description]
    rows = [["" if v is None else (f"{v:,.2f}" if isinstance(v, float) else str(v)) for v in r]
            for r in cur.fetchall()]
    widths = [max(len(c), *(len(r[i]) for r in rows)) if rows else len(c) for i, c in enumerate(cols)]
    line = lambda vals: " | ".join(v.ljust(w) for v, w in zip(vals, widths))  # noqa: E731
    out = [line(cols), "-+-".join("-" * w for w in widths)] + [line(r) for r in rows]
    return "\n".join(out) + f"\n({len(rows)} rows)"


def cmd_analytics(a: argparse.Namespace) -> int:
    conn = connect(Path(a.db))
    path = Path(a.sql)
    text = re.sub(r"\n/\* RESULT.*?\*/\n", "\n", path.read_text(encoding="utf-8"), flags=re.S)
    run = conn.execute("SELECT as_of_date, rule_version FROM v_current_run").fetchone()
    parts = text.split(";\n")
    rebuilt: List[str] = []
    md = [f"# Analytics results (as of {run[0]}, rulebook {run[1]})\n"]
    for part in parts[:-1]:
        cur = conn.execute(part)
        table = _format_table(cur)
        title = next((l[3:].strip() for l in part.splitlines() if re.match(r"-- Q\d", l)), "query")
        print(f"\n{title}\n{table}")
        md.append(f"## {title}\n\n```\n{table}\n```\n")
        rebuilt.append(f"{part};\n/* RESULT (as of {run[0]}, rulebook {run[1]})\n{table}\n*/\n")
    rebuilt.append(parts[-1])
    path.write_text("".join(rebuilt), encoding="utf-8")
    (Path(a.out) / "analytics_results.md").write_text("\n".join(md), encoding="utf-8")
    return 0


def _report(conn: sqlite3.Connection, out: Path) -> None:
    from .report import build_report
    path = build_report(conn, out / "control_tower.html")
    log.info("output    report -> %s", path)


def cmd_report(a: argparse.Namespace) -> int:
    _report(connect(Path(a.db)), Path(a.out))
    return 0


def cmd_all(a: argparse.Namespace) -> int:
    start = a.as_of - dt.timedelta(days=a.history_days)
    ns = lambda **kw: argparse.Namespace(**{**vars(a), **kw})  # noqa: E731
    steps = [
        ("backfill", ns(start=start, to=a.as_of - dt.timedelta(days=1), every=1, extract_date=a.as_of)),
        ("run", ns(no_report=True)),
        ("whatif", ns(base=a.rules)),
        ("analytics", a),
        ("report", a),
    ]
    for name, ns in steps:
        log.info("==== %s ====", name)
        rc = COMMANDS[name](ns)
        if rc:
            return rc
    return 0


COMMANDS = {"run": cmd_run, "backfill": cmd_backfill, "whatif": cmd_whatif, "explain": cmd_explain,
            "analytics": cmd_analytics, "report": cmd_report, "all": cmd_all}


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="pipeline.py", description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--db", default=str(ROOT / "warehouse" / "crm.db"))
    p.add_argument("--raw", default=str(ROOT / "data" / "raw"))
    p.add_argument("--out", default=str(ROOT / "output"))
    p.add_argument("--rules", default=str(ROOT / "config" / "rules_v1.json"))
    p.add_argument("--quiet", action="store_true")
    sub = p.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("run")
    s.add_argument("--as-of", type=_date, required=True, help="business 'today', e.g. 2026-11-16")
    s.add_argument("--no-report", action="store_true")

    s = sub.add_parser("backfill")
    s.add_argument("--from", dest="start", type=_date, required=True)
    s.add_argument("--to", type=_date, required=True)
    s.add_argument("--every", type=int, default=1, help="days between snapshots")
    s.add_argument("--extract-date", type=_date, default=None, help="date of the extract (default: --to)")

    s = sub.add_parser("whatif")
    s.add_argument("--as-of", type=_date, required=True)
    s.add_argument("--base", default=str(ROOT / "config" / "rules_v1.json"))
    s.add_argument("--candidate", default=str(ROOT / "config" / "rules_v2.json"))

    s = sub.add_parser("explain")
    s.add_argument("lead_id")
    s.add_argument("--as-of", type=_date, default=None)
    s.add_argument("--rules-version", default=None)

    s = sub.add_parser("analytics")
    s.add_argument("--sql", default=str(ROOT / "sql" / "analytics.sql"))

    sub.add_parser("report")

    s = sub.add_parser("all")
    s.add_argument("--as-of", type=_date, required=True)
    s.add_argument("--history-days", type=int, default=60)
    s.add_argument("--candidate", default=str(ROOT / "config" / "rules_v2.json"))
    s.add_argument("--sql", default=str(ROOT / "sql" / "analytics.sql"))
    return p


def main(argv: Optional[List[str]] = None) -> int:
    a = build_parser().parse_args(argv)
    if a.cmd != "explain":
        tag = a.cmd + (f"_{a.as_of}" if getattr(a, "as_of", None) else "")
        setup_logging(Path(a.out), tag, quiet=a.quiet)
    return COMMANDS[a.cmd](a)
