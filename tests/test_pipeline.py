"""Transform + load end to end on the real extract and on tiny crafted inputs."""
import copy
import datetime as dt
import shutil
import sqlite3
import tempfile
import unittest
from pathlib import Path

from helpers import CFG, ROOT, TODAY
from crm_etl.cli import main
from crm_etl.extract import extract
from crm_etl.lifecycle import classify_all
from crm_etl.load import AuditFailed, RuleVersionConflict, connect, publish
from crm_etl.transform import transform

RAW = ROOT / "data" / "raw"


def raw_row(file, n, **kw):
    kw.update(_file=file, _row=n)
    return kw


def lead_row(lid, email, n, created="2026-10-01", phone="+91 9800000000", company="Acme", status="New"):
    return raw_row("leads.csv", n, lead_id=lid, first_name="Ann", last_name="Lee", email=email, phone=phone,
                   company=company, company_size="50", industry="Retail", country="India", source="Website",
                   lead_status=status, created_date=created, owner="")


class Transform(unittest.TestCase):
    def mini(self, leads, activities=(), orders=()):
        raw = {"leads": list(leads), "activities": list(activities), "opportunities": [],
               "orders": list(orders), "tickets": []}
        return transform(raw, TODAY)

    def test_duplicates_merge_and_children_follow_the_master(self):
        data = self.mini(
            [lead_row("L1", "ann@acme.com", 2, created="2026-01-01"),
             lead_row("L9", "  ANN@ACME.COM ", 3, created="2026-11-10", phone="", status="Qualified")],
            activities=[raw_row("activities.csv", 2, activity_id="A1", lead_id="L9",
                                activity_type="meeting", activity_date="2026-11-11")])
        self.assertEqual(list(data.leads), ["L1"])
        golden = data.leads["L1"]
        self.assertEqual(golden["created_date"], dt.date(2026, 1, 1))   # first touch kept
        self.assertEqual(golden["lead_status"], "Qualified")            # freshest status wins
        self.assertEqual(golden["phone"], "+919800000000")              # blank never overwrites
        self.assertEqual(data.activities[0]["lead_id"], "L1")
        self.assertEqual(data.activities[0]["source_lead_id"], "L9")

    def test_unusable_records_are_quarantined_with_a_reason(self):
        data = self.mini(
            [lead_row("L1", "ok@acme.com", 2),
             lead_row("L2", "", 3, phone="", company=""),
             lead_row("L3", "a@b", 4, phone="", company="Test Co")],
            activities=[raw_row("activities.csv", 2, activity_id="A1", lead_id="L2", activity_type="web_visit",
                                activity_date="2026-11-01"),
                        raw_row("activities.csv", 3, activity_id="A2", lead_id="L7", activity_type="web_visit",
                                activity_date="2026-11-01"),
                        raw_row("activities.csv", 4, activity_id="A3", lead_id="L1", activity_type="demo_request",
                                activity_date="2026-12-23"),
                        raw_row("activities.csv", 5, activity_id="A4", lead_id="L1", activity_type="call",
                                activity_date="2026-11-01"),
                        raw_row("activities.csv", 6, activity_id="A4", lead_id="L1", activity_type="call",
                                activity_date="2026-11-01")])
        reasons = {r.record_id: r.reason_code for r in data.rejects}
        self.assertEqual(reasons, {"L2": "anonymous_record", "L3": "no_valid_contact+test_record",
                                   "A1": "parent_lead_quarantined", "A2": "orphan_lead_id",
                                   "A3": "future_dated", "A4": "duplicate_record"})
        self.assertEqual(len(data.activities), 1)

    def test_bad_order_amount_and_inverted_contract(self):
        data = self.mini([lead_row("L1", "ok@acme.com", 2)], orders=[
            raw_row("orders.csv", 2, order_id="O1", lead_id="L1", order_date="2026-05-01", amount="$1,000",
                    contract_end_date="2027-05-01"),
            raw_row("orders.csv", 3, order_id="O2", lead_id="L1", order_date="2026-05-01", amount="free",
                    contract_end_date="2027-05-01"),
            raw_row("orders.csv", 4, order_id="O3", lead_id="L1", order_date="2026-05-01", amount="10",
                    contract_end_date="2026-04-01")])
        self.assertEqual([o["amount"] for o in data.orders], [1000.0])
        self.assertEqual({r.record_id: r.reason_code for r in data.rejects},
                         {"O2": "amount_invalid", "O3": "contract_end_before_start"})

    def test_real_extract_conserves_every_row(self):
        data = transform(extract(RAW), TODAY)
        for src, c in data.counts.items():
            with self.subTest(src=src):
                self.assertEqual(c["raw"], c["clean"] + c["quarantined"] + c.get("merged_duplicates", 0))
        self.assertEqual(len(data.leads), 240)
        self.assertEqual(len(data.merges), 10)


class Load(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.data = transform(extract(RAW), TODAY)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def counts(self, conn):
        return {t: conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
                for t in ("dim_lead", "fct_activity", "fct_order", "dq_rejects", "dq_issues", "lead_lifecycle")}

    def test_rerun_is_idempotent(self):
        conn = connect(self.tmp / "w.db")
        routes = classify_all(self.data, TODAY, CFG)
        publish(conn, self.data, routes, TODAY, CFG, "nightly")
        first = self.counts(conn)
        publish(conn, self.data, routes, TODAY, CFG, "nightly")
        self.assertEqual(self.counts(conn), first)
        self.assertEqual(first["lead_lifecycle"], 240)

    def test_failed_audit_publishes_nothing(self):
        conn = connect(self.tmp / "w.db")
        good = classify_all(self.data, TODAY, CFG)
        publish(conn, self.data, good, TODAY, CFG, "nightly")
        before = self.counts(conn)
        with self.assertRaises(AuditFailed):
            publish(conn, self.data, good[:-5], TODAY, CFG, "nightly")  # 5 leads lost in routing
        self.assertEqual(self.counts(conn), before)
        status = conn.execute("SELECT status FROM run_log ORDER BY run_id DESC LIMIT 1").fetchone()[0]
        self.assertEqual(status, "FAILED")

    def test_editing_a_published_rulebook_is_refused(self):
        conn = connect(self.tmp / "w.db")
        publish(conn, self.data, classify_all(self.data, TODAY, CFG), TODAY, CFG, "nightly")
        edited = copy.deepcopy(CFG)
        edited["params"]["sql_threshold"] = 70
        edited["_hash"] = "different"
        with self.assertRaises(RuleVersionConflict):
            publish(conn, self.data, classify_all(self.data, TODAY, edited), TODAY, edited, "nightly")

    def test_new_rule_version_keeps_history(self):
        conn = connect(self.tmp / "w.db")
        publish(conn, self.data, classify_all(self.data, TODAY, CFG), TODAY, CFG, "nightly")
        v1_rows = conn.execute("SELECT lead_id, stage FROM lead_lifecycle WHERE rule_version='v1' "
                               "ORDER BY lead_id").fetchall()
        v2 = copy.deepcopy(CFG)
        v2.update(version="v2", _hash="v2hash")
        v2["params"]["sql_threshold"] = 70
        publish(conn, self.data, classify_all(self.data, TODAY, v2), TODAY, v2, "whatif")
        self.assertEqual(conn.execute("SELECT lead_id, stage FROM lead_lifecycle WHERE rule_version='v1' "
                                      "ORDER BY lead_id").fetchall(), v1_rows)
        current = conn.execute("SELECT DISTINCT rule_version FROM v_lifecycle_current").fetchall()
        self.assertEqual([r[0] for r in current], ["v1"])  # a what-if never becomes "current"


class Cli(unittest.TestCase):
    def test_run_writes_one_queue_per_team(self):
        tmp = Path(tempfile.mkdtemp())
        try:
            rc = main(["--db", str(tmp / "w.db"), "--out", str(tmp / "out"), "--quiet",
                       "run", "--as-of", str(TODAY)])
            self.assertEqual(rc, 0)
            queues = sorted(p.name for p in (tmp / "out" / "queues").glob("*.csv"))
            self.assertEqual(len(queues), len(CFG["teams"]))
            self.assertTrue((tmp / "out" / "rejects.csv").exists())
            self.assertTrue((tmp / "out" / "control_tower.html").exists())
            total = sum(len(p.read_text(encoding="utf-8").strip().splitlines()) - 1
                        for p in (tmp / "out" / "queues").glob("*.csv"))
            self.assertEqual(total, 240)  # every lead in exactly one queue
        finally:
            import logging
            for h in list(logging.getLogger("crm_etl").handlers):
                h.close()
                logging.getLogger("crm_etl").removeHandler(h)
            shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
