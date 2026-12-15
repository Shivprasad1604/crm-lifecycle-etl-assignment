-- Warehouse schema (SQLite). Created idempotently on every run.
--
-- Three kinds of table:
--   * clean entity tables (dim_/fct_): full refresh from the latest extract
--   * partitioned history: lead_lifecycle (as_of_date, rule_version) and dq_* (extract_date);
--     a run deletes and rewrites ONLY its own partition, so re-runs never duplicate
--     and other dates / rule versions are never touched
--   * audit log: run_log (append-only, one row per attempt, including failed ones)

PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS rule_versions (
    rule_version   TEXT PRIMARY KEY,
    sha256         TEXT NOT NULL,
    effective_from TEXT,
    description    TEXT,
    rules_json     TEXT NOT NULL,
    registered_at  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS run_log (
    run_id        INTEGER PRIMARY KEY AUTOINCREMENT,
    mode          TEXT NOT NULL,          -- nightly | backfill | whatif
    extract_date  TEXT NOT NULL,
    as_of_date    TEXT NOT NULL,
    rule_version  TEXT NOT NULL,
    started_at    TEXT NOT NULL,
    finished_at   TEXT,
    status        TEXT NOT NULL,          -- RUNNING | PUBLISHED | FAILED
    counts_json   TEXT,
    audits_json   TEXT,
    error         TEXT
);

CREATE TABLE IF NOT EXISTS dim_lead (
    lead_id          TEXT PRIMARY KEY,
    first_name       TEXT,
    last_name        TEXT,
    email            TEXT UNIQUE,
    phone            TEXT,
    company          TEXT,
    company_size     INTEGER,
    industry         TEXT,
    country_code     TEXT,
    source           TEXT,
    lead_status      TEXT NOT NULL,
    created_date     TEXT NOT NULL,
    owner            TEXT,
    merged_from      TEXT,                 -- comma-separated duplicate ids folded into this lead
    extract_date     TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS lead_id_map (
    source_lead_id TEXT PRIMARY KEY,
    master_lead_id TEXT NOT NULL REFERENCES dim_lead(lead_id),
    match_key      TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS fct_activity (
    activity_id    TEXT PRIMARY KEY,
    lead_id        TEXT NOT NULL REFERENCES dim_lead(lead_id),
    source_lead_id TEXT NOT NULL,
    activity_type  TEXT NOT NULL,
    activity_date  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS fct_opportunity (
    opp_id         TEXT PRIMARY KEY,
    lead_id        TEXT NOT NULL REFERENCES dim_lead(lead_id),
    source_lead_id TEXT NOT NULL,
    stage          TEXT NOT NULL,
    is_open        INTEGER NOT NULL,
    amount         REAL NOT NULL CHECK (amount > 0),
    close_date     TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS fct_order (
    order_id          TEXT PRIMARY KEY,
    lead_id           TEXT NOT NULL REFERENCES dim_lead(lead_id),
    source_lead_id    TEXT NOT NULL,
    order_date        TEXT NOT NULL,
    amount            REAL NOT NULL CHECK (amount > 0),
    contract_end_date TEXT NOT NULL CHECK (contract_end_date > order_date)
);

CREATE TABLE IF NOT EXISTS fct_ticket (
    ticket_id      TEXT PRIMARY KEY,
    lead_id        TEXT NOT NULL REFERENCES dim_lead(lead_id),
    source_lead_id TEXT NOT NULL,
    opened_date    TEXT NOT NULL,
    status         TEXT NOT NULL,
    severity       TEXT NOT NULL,
    is_open        INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS dq_rejects (
    extract_date  TEXT NOT NULL,
    source_file   TEXT NOT NULL,
    source_row    INTEGER NOT NULL,
    record_id     TEXT,
    lead_id       TEXT,
    reason_code   TEXT NOT NULL,
    reason_detail TEXT NOT NULL,
    raw_record    TEXT NOT NULL,
    PRIMARY KEY (extract_date, source_file, source_row)
);

CREATE TABLE IF NOT EXISTS dq_issues (
    extract_date   TEXT NOT NULL,
    source_file    TEXT NOT NULL,
    record_id      TEXT,
    field          TEXT NOT NULL,
    issue_code     TEXT NOT NULL,
    severity       TEXT NOT NULL,
    original_value TEXT,
    cleaned_value  TEXT
);
CREATE INDEX IF NOT EXISTS ix_dq_issues_date ON dq_issues(extract_date);

CREATE TABLE IF NOT EXISTS dq_merges (
    extract_date             TEXT NOT NULL,
    master_lead_id           TEXT NOT NULL,
    merged_lead_id           TEXT NOT NULL,
    match_key                TEXT NOT NULL,
    master_created           TEXT,
    merged_created           TEXT,
    fields_taken_from_merged TEXT,
    PRIMARY KEY (extract_date, merged_lead_id)
);

-- One row per lead per as-of date per rule version: the daily snapshot.
CREATE TABLE IF NOT EXISTS lead_lifecycle (
    as_of_date            TEXT NOT NULL,
    rule_version          TEXT NOT NULL,
    lead_id               TEXT NOT NULL,
    stage                 TEXT NOT NULL,
    stage_group           TEXT NOT NULL,
    team                  TEXT NOT NULL,
    priority              TEXT NOT NULL CHECK (priority IN ('P1','P2','P3','P4')),
    respond_by            TEXT NOT NULL,
    rule_id               TEXT NOT NULL,
    reason                TEXT NOT NULL,
    cc_teams              TEXT NOT NULL,   -- JSON array
    contact_policy        TEXT NOT NULL,
    score                 INTEGER NOT NULL CHECK (score BETWEEN 0 AND 100),
    score_breakdown       TEXT NOT NULL,   -- JSON
    segment               TEXT NOT NULL,
    funnel_depth          INTEGER NOT NULL,
    value                 REAL NOT NULL,
    ltv                   REAL NOT NULL,
    days_to_contract_end  INTEGER,
    trace_json            TEXT NOT NULL,
    facts_json            TEXT NOT NULL,
    PRIMARY KEY (as_of_date, rule_version, lead_id)
);
CREATE INDEX IF NOT EXISTS ix_lifecycle_lead ON lead_lifecycle(lead_id, as_of_date);

-- The partition the business should look at: the latest published nightly run.
DROP VIEW IF EXISTS v_current_run;
CREATE VIEW v_current_run AS
SELECT as_of_date, rule_version
FROM run_log
WHERE mode = 'nightly' AND status = 'PUBLISHED'
ORDER BY as_of_date DESC, run_id DESC
LIMIT 1;

DROP VIEW IF EXISTS v_lifecycle_current;
CREATE VIEW v_lifecycle_current AS
SELECT l.*
FROM lead_lifecycle l
JOIN v_current_run r USING (as_of_date, rule_version);

-- Stage-to-stage movements between consecutive snapshots (the "time machine").
DROP VIEW IF EXISTS v_stage_transitions;
CREATE VIEW v_stage_transitions AS
SELECT * FROM (
    SELECT lead_id, rule_version, as_of_date,
           LAG(stage) OVER (PARTITION BY lead_id, rule_version ORDER BY as_of_date) AS from_stage,
           stage AS to_stage
    FROM lead_lifecycle
) WHERE from_stage IS NOT NULL AND from_stage <> to_stage;
