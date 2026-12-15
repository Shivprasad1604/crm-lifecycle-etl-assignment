# Analytics results (as of 2026-11-16, rulebook v1)

## Q1. How many leads sit in each lifecycle stage?

```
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
```

## Q2. What is the workload (lead count) per team and priority?

```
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
```

## Q3. How much customer lifetime value is in the renewal window?

```
ends_in    | owned_by | customers | ltv_in_window | total_ltv_in_window
-----------+----------+-----------+---------------+--------------------
0-30 days  | Renewals | 5         | 46,000.00     | 423,000.00         
0-30 days  | Service  | 2         | 120,000.00    | 423,000.00         
31-60 days | Renewals | 4         | 252,000.00    | 423,000.00         
31-60 days | Service  | 1         | 5,000.00      | 423,000.00         
(4 rows)
```

## Q4. Which lead source produces the best share of SQL-or-better leads?

```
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
```

## Q5. Which customers have a high-severity open ticket, ranked by value?

```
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
```
