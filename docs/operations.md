# Part D: Quality and operations

## Tests

`python -m unittest discover -s tests` runs 56 tests in about 1 second (pytest also works):

* **Cleaning** ([test_clean.py](../tests/test_clean.py)): every messy pattern found in the extract (emails, phones, 10 country spellings, 3 date formats, amounts, casing).
* **Routing** ([test_routing.py](../tests/test_routing.py)): one test per stage and priority band, the precedence collisions (escalation vs renewal, escalation vs lapse, disqualified vs hot), cc teams, scoring decay, caps and bounds, the rule engine, rulebook validation, and the 60 → 70 rule change.
* **Pipeline** ([test_pipeline.py](../tests/test_pipeline.py)): dedupe and child re-attachment, every quarantine reason, row conservation on the real extract, **idempotent re-run**, **a failed audit publishes nothing**, **editing a published rulebook is refused**, **a new rule version keeps old history**, and one queue file per team covering every lead exactly once.

## Running it nightly in production

```
cron / Airflow, 02:00:   python pipeline.py run --as-of {{ ds }}   (exit code ≠ 0 → page the on-call)
```

1. **Land** the CRM exports in a dated folder (`raw/2026-11-16/`). Raw files are never overwritten, so any night can be replayed.
2. **Run** with `--as-of` = the business date of the export, never the clock. A rerun of the same date replaces that date's partition and nothing else, so retries are safe.
3. **Publish** happens only inside the transaction, after the audits. Queue files are written after the commit, each one atomically (temp file + rename), so a team never opens a half-written queue.
4. **Deliver**: the queues go into the CRM as owner + task, the suppression list goes to the email tool, and the Control Tower goes to team leads.
5. Swap SQLite for the company warehouse (Postgres, BigQuery or Snowflake): the schema is plain SQL and the load layer is the only module that touches the database.

## Detecting a bad run

Three layers, all automatic:

| Layer | What it catches | Effect |
|---|---|---|
| **Schema check** at extract | a missing file or column, a renamed header | run fails before anything is read |
| **Quality gates (FAIL)** inside the load transaction | row leak (raw ≠ clean + quarantined + merged), quarantine rate above 20% for any file (circuit breaker, e.g. a new date format), orphaned children, duplicate emails, a lead without exactly one route, an unknown team, a customer in a prospect stage, a critical-ticket customer not suppressed | **ROLLBACK**: nothing is published, yesterday's queues stay live, `run_log.status = FAILED` with the reason, exit code 2 |
| **Drift alarm (WARN)** | any stage whose size changes more than 50% (and by at least 10 leads) against the previous snapshot | published, but flagged in the log, `run_log` and the Control Tower for a human to check |

`run_log` records every attempt: row counts per stage, every audit result, the rulebook version and its hash. "What did we publish on the 14th, and with which rules?" is one query.

## Changing a rule without rewriting history

Example: "SQL threshold moves from 60 to 70".

1. **Copy, don't edit.** Create `rules_v2.json` with `sql_threshold: 70` and `effective_from: 2026-11-17`. Rulebooks are immutable once used: the warehouse stores each version's SHA-256, and a run with an edited v1 is refused (`RuleVersionConflict`).
2. **Preview.** `python pipeline.py whatif --as-of 2026-11-16 --candidate config/rules_v2.json` writes v2 *next to* v1, in partition `(2026-11-16, v2)`, and lists every lead that would change team, stage or priority (`output/whatif_v1_vs_v2.csv`, plus a section in the Control Tower). Today: 0 leads, because the 60–69 band is all rep-Qualified.
3. **Approve and switch.** Point the nightly job at v2 from 2026-11-17. New snapshots carry `rule_version = v2`.
4. **History stays true.** Snapshots up to 2026-11-16 stay `v1`, exactly as the teams saw them. Reports that span the change can filter or group by `rule_version`. To compare like with like, backfill v2 over past dates: it writes v2 partitions alongside v1 and never overwrites them.
5. **Roll back** by pointing the job back at v1. Nothing needs repairing.

## Stretch goals covered

* **Rule table in configuration**: [config/rules_v1.json](../config/rules_v1.json), validated on load.
* **Stage moves over time**: daily snapshots in `lead_lifecycle`, the `v_stage_transitions` view, `explain` shows each lead's history, and a Sankey in the Control Tower.
* **Incremental loading**: not built (a full refresh is right at 1.5k rows). The design: a row hash per source record, an upsert of changed rows only, and `dim_lead` as SCD2. Only `load._write_entities` changes.
