-- Part C: analytics on the warehouse (SQLite).
--
-- All questions read v_lifecycle_current = the latest PUBLISHED nightly run
-- (as_of 2026-11-16, rulebook v1). Results below each query are written back
-- automatically by `python pipeline.py analytics`, so they can never go stale.
-- Run one by hand with:  sqlite3 warehouse/crm.db < sql/analytics.sql


-- Q1. How many leads sit in each lifecycle stage?
--     Stages are listed in precedence order (the order the rulebook checks them).
SELECT l.stage,
       l.stage_group,
       COUNT(*)                                            AS leads,
       ROUND(100.0 * COUNT(*) / SUM(COUNT(*)) OVER (), 1) AS pct
FROM v_lifecycle_current l
JOIN rule_versions rv USING (rule_version)
GROUP BY l.stage, l.stage_group
ORDER BY json_extract(MAX(rv.rules_json), '$.stages."' || l.stage || '".order');
/* RESULT (as of 2026-11-16, rulebook v1)
stage                         | stage_group | leads | pct  
------------------------------+-------------+-------+------
Customer - Support Escalation | Customer    | 7     | 2.90 
Customer - Renewal Due        | Customer    | 9     | 3.80 
Customer - Lapsed             | Customer    | 15    | 6.30 
Customer - Onboarding         | Customer    | 16    | 6.70 
Customer - Active             | Customer    | 15    | 6.30 
Opportunity                   | Pipeline    | 23    | 9.60 
Disqualified                  | Closed      | 11    | 4.60 
SQL                           | Pipeline    | 26    | 10.80
Lost                          | Closed      | 7     | 2.90 
MQL                           | Pipeline    | 28    | 11.70
Dormant                       | Closed      | 10    | 4.20 
Subscriber                    | Pipeline    | 73    | 30.40
(12 rows)
*/


-- Q2. What is the workload (lead count) per team and priority?
--     P1 = respond within 1 day, P2 = 3 days, P3 = 7 days, P4 = 30 days.
SELECT team,
       SUM(priority = 'P1') AS p1,
       SUM(priority = 'P2') AS p2,
       SUM(priority = 'P3') AS p3,
       SUM(priority = 'P4') AS p4,
       COUNT(*)             AS total,
       MIN(respond_by)      AS earliest_due
FROM v_lifecycle_current
GROUP BY team
ORDER BY p1 DESC, total DESC;
/* RESULT (as of 2026-11-16, rulebook v1)
team                          | p1 | p2 | p3 | p4 | total | earliest_due
------------------------------+----+----+----+----+-------+-------------
Enterprise Sales              | 8  | 8  | 4  | 0  | 20    | 2026-11-17  
Inside Sales                  | 7  | 17 | 33 | 0  | 57    | 2026-11-17  
Customer Success (Onboarding) | 7  | 9  | 0  | 0  | 16    | 2026-11-17  
Service                       | 7  | 0  | 0  | 0  | 7     | 2026-11-17  
Renewals                      | 5  | 4  | 0  | 0  | 9     | 2026-11-17  
Marketing Nurture             | 0  | 2  | 71 | 11 | 84    | 2026-11-19  
Reactivation                  | 0  | 0  | 5  | 12 | 17    | 2026-11-23  
Account Management            | 0  | 0  | 15 | 0  | 15    | 2026-11-23  
Win-back                      | 0  | 5  | 10 | 0  | 15    | 2026-11-19  
(9 rows)
*/


-- Q3. How much customer lifetime value is in the renewal window?
--     LTV = sum of all order amounts of the customer. Renewal window = latest
--     contract ends in 0..90 days. This uses the FACT, not the stage, so customers
--     that Service owns because of an escalation still count (Renewals is cc'd
--     on them). The split shows who owns that money today.
SELECT CASE WHEN days_to_contract_end <= 30 THEN '0-30 days'
            WHEN days_to_contract_end <= 60 THEN '31-60 days'
            ELSE '61-90 days' END                      AS ends_in,
       team                                            AS owned_by,
       COUNT(*)                                        AS customers,
       SUM(ltv)                                        AS ltv_in_window,
       SUM(SUM(ltv)) OVER ()                           AS total_ltv_in_window
FROM v_lifecycle_current
WHERE stage_group = 'Customer'
  AND days_to_contract_end BETWEEN 0 AND 90
GROUP BY ends_in, owned_by
ORDER BY ends_in, owned_by;
/* RESULT (as of 2026-11-16, rulebook v1)
ends_in    | owned_by | customers | ltv_in_window | total_ltv_in_window
-----------+----------+-----------+---------------+--------------------
0-30 days  | Renewals | 5         | 46,000.00     | 423,000.00         
0-30 days  | Service  | 2         | 120,000.00    | 423,000.00         
31-60 days | Renewals | 4         | 252,000.00    | 423,000.00         
31-60 days | Service  | 1         | 5,000.00      | 423,000.00         
(4 rows)
*/


-- Q4. Which lead source produces the best share of SQL-or-better leads?
--     "SQL or better" = the deepest stage the evidence proves the lead EVER
--     reached is SQL (3), Opportunity (4) or Customer (5). This is funnel_depth,
--     not the current stage: a lapsed customer or a lost deal still counts as a
--     success of its source. Source is first-touch (kept from the oldest
--     duplicate on merge).
SELECT d.source,
       COUNT(*)                                              AS leads,
       SUM(l.funnel_depth >= 3)                              AS sql_or_better,
       ROUND(100.0 * SUM(l.funnel_depth >= 3) / COUNT(*), 1) AS sql_or_better_pct,
       SUM(l.funnel_depth = 5)                               AS became_customer,
       RANK() OVER (ORDER BY 1.0 * SUM(l.funnel_depth >= 3) / COUNT(*) DESC) AS rank
FROM v_lifecycle_current l
JOIN dim_lead d USING (lead_id)
GROUP BY d.source
ORDER BY rank;
/* RESULT (as of 2026-11-16, rulebook v1)
source      | leads | sql_or_better | sql_or_better_pct | became_customer | rank
------------+-------+---------------+-------------------+-----------------+-----
Trade Show  | 30    | 19            | 63.30             | 8               | 1   
Webinar     | 34    | 21            | 61.80             | 9               | 2   
Paid Search | 34    | 19            | 55.90             | 12              | 3   
Referral    | 34    | 18            | 52.90             | 8               | 4   
Website     | 40    | 20            | 50.00             | 9               | 5   
Partner     | 36    | 15            | 41.70             | 8               | 6   
Outbound    | 32    | 13            | 40.60             | 8               | 7   
(7 rows)
*/


-- Q5. Which customers have a high-severity open ticket, ranked by value?
--     Open = any status other than Closed (Open, Pending, Escalated).
SELECT RANK() OVER (ORDER BY l.ltv DESC)       AS rank,
       l.lead_id,
       d.company,
       l.ltv,
       t.ticket_id,
       t.status                                AS ticket_status,
       t.opened_date,
       l.days_to_contract_end,
       l.team                                  AS owned_by
FROM v_lifecycle_current l
JOIN dim_lead d   USING (lead_id)
JOIN fct_ticket t USING (lead_id)
WHERE l.stage_group = 'Customer'
  AND t.is_open = 1
  AND t.severity = 'High'
ORDER BY rank, t.opened_date;
/* RESULT (as of 2026-11-16, rulebook v1)
rank | lead_id | company              | ltv        | ticket_id | ticket_status | opened_date | days_to_contract_end | owned_by
-----+---------+----------------------+------------+-----------+---------------+-------------+----------------------+---------
1    | L0118   | Pioneer Finance 91   | 120,000.00 | T00042    | Open          | 2026-11-11  | 359                  | Service 
2    | L0175   | Summit Labs 79       | 60,000.00  | T00065    | Open          | 2026-11-06  | 12                   | Service 
2    | L0139   | Apex Foods 36        | 60,000.00  | T00053    | Escalated     | 2026-11-11  | 29                   | Service 
4    | L0228   | Apex Health 48       | 24,000.00  | T00079    | Escalated     | 2026-11-11  | -105                 | Service 
5    | L0133   | Cedar Studio 72      | 12,000.00  | T00049    | Escalated     | 2026-11-09  | -70                  | Service 
6    | L0037   | Pioneer Logistics 58 | 5,000.00   | T00017    | Open          | 2026-11-09  | -268                 | Service 
6    | L0123   | North Finance 65     | 5,000.00   | T00044    | Open          | 2026-11-14  | 35                   | Service 
(7 rows)
*/
