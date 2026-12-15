"""Extract: read the five CSV extracts as text, keeping file and line for lineage."""
from __future__ import annotations

import csv
import logging
from pathlib import Path
from typing import Dict, List

log = logging.getLogger("crm_etl.extract")

SOURCES = {
    "leads": ("leads.csv", ["lead_id", "first_name", "last_name", "email", "phone", "company",
                            "company_size", "industry", "country", "source", "lead_status",
                            "created_date", "owner"]),
    "activities": ("activities.csv", ["activity_id", "lead_id", "activity_type", "activity_date"]),
    "opportunities": ("opportunities.csv", ["opp_id", "lead_id", "stage", "amount", "close_date"]),
    "orders": ("orders.csv", ["order_id", "lead_id", "order_date", "amount", "contract_end_date"]),
    "tickets": ("tickets.csv", ["ticket_id", "lead_id", "opened_date", "status", "severity"]),
}


class SchemaError(Exception):
    """A source file is missing or does not have the expected columns. Fails the run."""


Rows = List[Dict[str, str]]


def read_source(raw_dir: Path, name: str) -> Rows:
    filename, columns = SOURCES[name]
    path = Path(raw_dir) / filename
    if not path.exists():
        raise SchemaError(f"missing source file: {path}")
    with open(path, newline="", encoding="utf-8-sig") as fh:
        reader = csv.DictReader(fh)
        missing = [c for c in columns if c not in (reader.fieldnames or [])]
        if missing:
            raise SchemaError(f"{filename}: missing columns {missing}")
        rows: Rows = []
        for row in reader:
            clean = {k: (v if v is not None else "") for k, v in row.items() if k is not None}
            clean["_file"] = filename
            clean["_row"] = reader.line_num  # physical line in the file, header = 1
            rows.append(clean)
    return rows


def extract(raw_dir: Path) -> Dict[str, Rows]:
    data = {}
    for name in SOURCES:
        data[name] = read_source(raw_dir, name)
        log.info("extract   %-18s rows=%d", SOURCES[name][0], len(data[name]))
    return data
