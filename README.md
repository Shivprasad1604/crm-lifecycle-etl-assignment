# CRM Lifecycle ETL

A nightly pipeline that turns five messy CRM extracts into **one trustworthy work queue per team**.
Every lead gets exactly one lifecycle stage, one owning team, a priority with a respond-by date,
and a reason a person can read. Nothing is dropped silently.

**Python 3.9+ standard library only. No `pip install`, no credentials, no network.** SQLite is the warehouse.

```bash
python pipeline.py all --as-of 2026-11-16      # full demo, ~4 seconds
python -m unittest discover -s tests            # 56 tests
```

Then open **`output/control_tower.html`** in a browser.

---

## What makes this different

| | |
|---|---|
| **Rules are data, not code** | Stages, precedence, thresholds, score weights and SLAs live in a versioned rulebook ([config/rules_v1.json](config/rules_v1.json)). Business owners can review it, and the Control Tower prints it in plain words. |
| **`explain` any lead** | `python pipeline.py explain L9006` shows that the lead was merged into L0133, why Service owns it, which rules matched, which were shadowed, and the lead's stage history. |
| **Rule changes never rewrite history** | Every snapshot is keyed by `(as_of_date, rule_version)`. Editing a rulebook that has already been used is **refused** (content hash check). `whatif` runs a new rulebook side by side and lists every lead that would move. |
| **Write-audit-publish** | Load and 20 quality checks run in one transaction. If a gate fails, the run rolls back, yesterday's queues stay in place, and the exit code is 2. |
| **Time machine** | `backfill` replays the lifecycle for each past day. The Control Tower shows a 30-day Sankey of how leads moved between stages. |
| **One owner, others kept informed** | When two teams qualify (for example, an escalated ticket during a renewal), precedence picks the owner and the other team is **cc'd**. Customers with critical tickets go on a **do-not-market** suppression list, which fixes the "customers with escalated tickets get sales emails" problem from the brief. |

## Commands

```bash
python pipeline.py run       --as-of 2026-11-16                       # the nightly job
python pipeline.py backfill  --from 2026-09-17 --to 2026-11-15         # daily snapshots (time machine)
python pipeline.py whatif    --as-of 2026-11-16 --candidate config/rules_v2.json   # SQL 60 -> 70
python pipeline.py explain   L0133                                     # decision trace for one lead
python pipeline.py analytics                                           # Part C, results written into sql/analytics.sql
python pipeline.py report                                              # rebuild the Control Tower
python pipeline.py all       --as-of 2026-11-16                        # all of the above, in order
```

"Today" is always passed as `--as-of`. The system clock is never used for business logic, so results are reproducible.
Global options: `--db`, `--raw`, `--out`, `--rules`, `--quiet`.

## Pipeline

```
data/raw/*.csv
   │ extract     schema check (fail fast), every row keeps file + line number
   ▼
transform        clean fields → quarantine (reason) → de-duplicate leads → re-attach children → DQ warnings
   │             conservation: raw = clean + quarantined + merged, for every file
   ▼
classify         facts per lead (as of a date) → rulebook, top-down → stage, team, priority, SLA, reason, cc, trace
   ▼
load + audit     one SQLite transaction: write → 20 quality checks → COMMIT or ROLLBACK
   ▼
outputs          team queues, rejects, merges, DQ issues, suppression list, run summary, Control Tower
```

## Results on the provided extract (as of 2026-11-16)

* 1,471 raw rows → **240 golden leads**. 10 duplicates merged, **33 records quarantined**, each with a reason.
* 761 field fixes and warnings logged on the records that were kept (dates, countries, casing, the `12345` phone placeholder, and more).
* Queues: Marketing Nurture 84 · Inside Sales 57 · Enterprise Sales 20 · Reactivation 17 · Onboarding 16 · Win-back 15 · Account Mgmt 15 · Renewals 9 · Service 7.
* **$423,000 of customer LTV** is in the 90-day renewal window. $125,000 of it belongs to customers with a critical ticket, so Service owns them and Renewals is cc'd.
* What-if SQL 60 → 70 moves **0 leads**: all 7 leads scoring 60–69 are already rep-Qualified, so the threshold is not binding today.

## Repository map

| Path | Contents |
|---|---|
| [docs/lifecycle_design.md](docs/lifecycle_design.md) | **Part A**: stages, entry conditions, ownership, precedence, assumed rules |
| [docs/decisions.md](docs/decisions.md) | Data problems found, assumptions, trade-offs, what I'd do with more time |
| [docs/operations.md](docs/operations.md) | **Part D**: running it nightly, detecting a bad run, rule changes |
| [config/](config/) | Rulebooks `rules_v1.json` (live) and `rules_v2.json` (what-if candidate) |
| [src/crm_etl/](src/crm_etl/) | `extract` → `clean`/`transform` → `facts`/`scoring` → `engine`/`lifecycle` → `load`/`audits` → `outputs`/`report` |
| [sql/schema.sql](sql/schema.sql) | Warehouse tables and views |
| [sql/analytics.sql](sql/analytics.sql) | **Part C**: the five questions, with results |
| [tests/](tests/) | Cleaning, routing and precedence, scoring, dedupe, quarantine, idempotency, rollback, rule versioning |
| [output/queues/](output/queues/) | One CSV per team (9 files, header-only if a queue is empty) |
| [output/rejects.csv](output/rejects.csv) | Every quarantined record: file, line, reason code, detail, raw values |
| `output/` (other) | `merged_duplicates.csv`, `dq_issues.csv`, `suppression_list.csv`, `whatif_v1_vs_v2.csv`, `run_summary.json`, `control_tower.html` |

`warehouse/crm.db` and `output/logs/` are generated and not committed. Any command recreates them.

## Data handling

The data is synthetic and provided by Furnishka for this assignment only. This repository is private.
It contains no credentials or tokens.
