# Decisions, assumptions and trade-offs

## Data problems found, and what the pipeline does with each

| Problem in the extract | Rows | Handling | Kept? |
|---|---|---|---|
| Same person twice (`L9000`–`L9009` copy `L00xx`; email differs only by case or padding) | 10 | Merged into the oldest record (golden record). Children re-pointed to it; `source_lead_id` is kept for lineage. → `merged_duplicates.csv` | merged |
| Anonymous visitors `L8000`–`L8004`: no email, phone or company | 5 | `anonymous_record` | quarantined |
| "Test Co" leads with broken emails (`john.doe@@mail.com`, `a@b`, …) and no phone | 4 | `no_valid_contact+test_record` | quarantined |
| Activities belonging to those anonymous leads | 5 | `parent_lead_quarantined` (cascade, so nothing is orphaned silently) | quarantined |
| Children pointing to leads that do not exist (`L7771`–`L7776`) | 9 | `orphan_lead_id`. **This includes 2 orders ($18,000) and 1 open High ticket (T00082).** These need a CRM admin, because they are real money and a real unhappy customer. | quarantined |
| Exact duplicate activity rows (same id and values) | 6 | `duplicate_record`, first copy kept | quarantined |
| Demo requests dated in the future (2026-11-26 … 2026-12-23) | 4 | `future_dated`. An activity cannot have happened after the extract. If they were *scheduled* demos, they belong in a calendar feed. | quarantined |
| Three date formats (`YYYY-MM-DD`, `DD/MM/YYYY`, `DD-Mon-YYYY`) | 178 | Parsed. 40 slash dates are ambiguous (both parts ≤ 12) and flagged `date_ambiguous`. | fixed |
| Country spelt 10 ways (India/india/IN, USA/US/United States, UK/United Kingdom, …) | 157 | ISO-3166 alpha-2 codes. 5 blank countries stay null. | fixed |
| Phone placeholder `12345` | 66 | Set to null. Other phones normalised to E.164. | fixed |
| US-format phone on a non-US lead | 76 | Kept, flagged `phone_country_mismatch` (warn). | warned |
| Status in mixed case (`NEW`, `qualified`, `CONVERTED`) | 45 | Canonical casing. | fixed |
| Amounts like `$48,000` | 19 | Numeric. A non-positive or non-numeric amount would be quarantined. | fixed |
| Email upper-case or padded | 15 | Trimmed and lower-cased (this is what reveals the duplicates). | fixed |
| Activity dated before its lead was created | 59 | Kept, flagged. Most likely anonymous web tracking stitched to the lead after the form fill. | warned |
| `company_size` blank | 13 | Null. Segment becomes "Unknown" and goes to Inside Sales. | warned |

Every fix and warning is a row in `dq_issues` (761 in total) with the before and after values. Every quarantined row is in `output/rejects.csv` with its file, line number, reason and raw values (33 in total).

**Quarantine vs. fix, the rule I used:** a record is quarantined only when acting on it would be wrong or impossible: it cannot be identified, cannot be contacted, has no parent, is a duplicate, or claims to be from the future. Everything else is fixed or flagged and **kept**. Throwing away a lead because its phone is `12345` would lose a real customer.

A leaked lead's email is not needed to explain why it was dropped. But the raw values are kept in `rejects.csv` so a CRM admin can fix the record at the source.

## Assumptions

* Business assumptions (renewal window, segments, cool-off, …) are listed with the question to ask in [lifecycle_design.md](lifecycle_design.md#business-rules-i-had-to-assume-and-the-question-i-would-ask).
* **Dates:** slash dates are day-first. No value in the data contradicts this (no second part above 12), but it cannot be proven either, so ambiguous values are flagged.
* **LTV** = sum of every order amount for the customer. Amounts are assumed to be in a single currency (USD, from the `$`).
* **Customer** = at least one order. `lead_status = Converted` without an order would be flagged `converted_without_order`. After de-duplication there are none: the two cases (`L9003`, `L9006`) were duplicates of customers.
* **Duplicates** are matched on normalised email. Without an email, the fallback key is first name + last name + company. There is no fuzzy matching, because a false merge is worse than a missed one.
* **Future-dated** means after the extract date. Open opportunities' `close_date` and orders' `contract_end_date` may legitimately be in the future.

## Time machine (backfill): what is exact and what is approximated

The extracts hold **current state**, not history, so past snapshots are reconstructed:

* **Exact:** which leads existed (created_date), activities and score at that date, orders and contract dates, ticket open dates.
* **Approximated:** a closed opportunity is treated as open in the 90 days before its close date. A ticket that is closed today is treated as open for 7 days after it was opened. `lead_status` is today's value (a known look-ahead leak).

In production none of this is needed: the nightly run writes a real snapshot each day, and `lead_lifecycle` becomes true history. The backfill shows the mechanism and the report; it is not evidence for past decisions.

## Trade-offs

* **Standard library + SQLite instead of pandas/dbt/DuckDB.** The dataset has 1,471 rows. Zero dependencies means the reviewer runs it in one command on any Python 3.9+. The SQL is portable to DuckDB or Postgres (window functions, views, `json_extract`).
* **Full refresh of entity tables** instead of incremental loading. That is correct and simple at this size, and idempotent by construction. [operations.md](operations.md) shows how it would become incremental.
* **A small JSON rule engine** instead of rules in Python `if` statements. It costs about 80 lines, and in return the business can read and diff the rulebook, a typo fails before any data is touched, the engine explains every decision, and rule changes are versioned.
* **Engagement-only score.** The brief asked for a score from activity data. Firmographic fit (company size) is used for *routing* (segment), not for scoring, so the two concerns stay separate and explainable.
* **SQL threshold 60 → 70 changes nothing today.** All 7 leads scoring 60–69 are rep-Qualified. I kept the scenario anyway: an honest "not binding" result is exactly what a what-if is for, and it shows that rep status drives most SQLs.

## What I would do with more time

1. **Incremental loads:** hash each source row, load only changed rows, and keep `dim_lead` as SCD type 2.
2. **Fuzzy duplicate matching** (name + company similarity, phone match) with a manual review queue instead of auto-merge.
3. **Ticket and opportunity history tables** from the CRM's audit log, so snapshots need no approximation.
4. **Score calibration**: fit weights to actual conversion (logistic regression on activity → won), and check the thresholds against rep capacity per queue.
5. **Push queues into the CRM** (owner + task) instead of CSV files, and alert team leads on P1s.
6. **A small rulebook UI** for business owners: edit, run a what-if, approve, then publish as a new version.
