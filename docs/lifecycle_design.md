# Part A: Lifecycle design

## Principles

1. **Evidence beats labels.** An order makes someone a customer, whatever `lead_status` says. Status is a rep's opinion: we use it, but behind harder evidence.
2. **One owner, others informed.** Every lead has exactly one owning team. A team that also has a stake is *cc'd*: it is told but does not act, so a customer never gets two people calling.
3. **Protect the relationship first, then revenue at risk, then new revenue.** That is the precedence order below.
4. **Every threshold is a parameter** in [config/rules_v1.json](../config/rules_v1.json), never a constant in code.

## Stages, entry conditions and owners (in precedence order)

The rulebook is checked top to bottom. **The first match owns the lead.** "Today" = `as_of` (2026-11-16).
*Customer* = at least one order. *Contract end* = the latest `contract_end_date` across the customer's orders.

| # | Stage | Entry condition (data available in the extracts) | Owning team | Priority |
|---|---|---|---|---|
| 1 | **Customer – Support Escalation** | customer AND an open ticket (Open / Pending / Escalated) that is severity High **or** status Escalated | Service | P1 |
| 2 | **Customer – Renewal Due** | customer AND contract end in 0–90 days | Renewals | P1 ≤30d, P2 ≤60d, else P3 |
| 3 | **Customer – Lapsed** | customer AND contract end in the past, with no later order | Win-back | P1 ≤30d ago, P2 ≤90d, else P3 |
| 4 | **Customer – Onboarding** | exactly one order AND first order ≤ 90 days ago | Customer Success (Onboarding) | P1 first 14 days, else P2 |
| 5 | **Customer – Active** | any other customer | Account Management | P2 if expansion signal (open opp or score ≥ 60), else P3 |
| 6 | **Opportunity** | an open opportunity (Qualification / Proposal / Negotiation) | Enterprise Sales if ≥250 employees or open deal ≥ $50k, otherwise Inside Sales | P1 Negotiation or closing ≤30d, P2 Proposal, P3 |
| 7 | **Disqualified** | `lead_status` = Disqualified | Marketing Nurture (newsletter only, `DO_NOT_SELL`) | P4 |
| 8 | **SQL** | score ≥ 60, OR (status Qualified AND touched ≤ 90 days ago), OR demo request ≤ 14 days ago | Enterprise / Inside Sales by segment | P1 demo ≤7d or score ≥80, else P2 |
| 9 | **Lost** | status Lost, OR only closed-lost opportunities (none won or open) | Reactivation | P3 after a 90-day cool-off, P4 during it |
| 10 | **MQL** | score ≥ 30, OR (status Working AND touched ≤ 90 days ago) | Inside Sales (qualifies all segments by phone) | P3 |
| 11 | **Dormant** | no activity and not created in the last 90 days | Reactivation | P4 |
| 12 | **Subscriber** | catch-all: an early lead below MQL | Marketing Nurture | P2 if created ≤7d ago, else P3 |

**Respond-by** = as_of + SLA (P1 1 day, P2 3, P3 7, P4 30).

**Lead score** (0–100) is engagement only, from activities. Weights reflect buying intent: demo request 30, meeting 20, form submit 15, call 8, email open 3, web visit 2. Each activity **decays with a 30-day half-life**, and each type is **capped** (for example, email opens add at most 9 points), so 40 newsletter opens can never make someone sales-ready. MQL = 30, SQL = 60, "hot" = 80. The thresholds were checked against the real distribution: 148 of 240 leads score under 10, and 7 score 60 or more.

## Why this order (precedence)

* **Service before everything.** Selling to, renewing or winning back a customer whose problem is unsolved burns the relationship. This rule fixes "customers with escalated tickets get sales emails": they are also put on the `DO_NOT_MARKET` suppression list until the ticket closes.
* **Renewal before Lapsed before Onboarding before Active.** Revenue at risk with a deadline comes first. A lapsed customer is a Win-back case even if a rep still calls them "Converted".
* **Opportunity before Disqualified and SQL.** An open deal is the strongest evidence of intent. If a rep disqualified a lead that still has an open opportunity, the data contradicts itself, and the deal owner should sort it out.
* **Disqualified before SQL.** A human decision beats an engagement score. If a disqualified lead becomes hot again, Inside Sales is cc'd so someone can reopen it on purpose.
* **SQL before Lost.** A lost lead that is engaging again (score ≥ 60 or a fresh demo request) goes back to Sales, not to the cool-off queue.
* **Customer stages never mix with prospect stages.** An audit checks this on every run.

**Cc rule.** All rules are evaluated, not just the first. A later match on a rule marked `cc_when_shadowed` (Renewals, Win-back, Onboarding, Opportunity, SQL) adds that team to `cc_teams`. Other later matches are only recorded in the trace. Today this affects 7 customers: Service owns them, and Renewals, Win-back or Onboarding is cc'd.

**Team ownership, why.** Inside Sales qualifies every MQL, because one team owning first contact keeps speed-to-lead high. Enterprise Sales takes over only from SQL onward, when deal size justifies a senior rep. Reactivation works prospects that went cold or were lost. Win-back works former *customers*, because the conversation is different ("what went wrong?" versus "is now a better time?").

## Business rules I had to assume, and the question I would ask

| # | Assumption | Question for the business |
|---|---|---|
| 1 | The renewal window is **90 days** before contract end, and a contract ends on the latest `contract_end_date`. | "When does Renewals start working a renewal, and do multi-year or overlapping orders exist?" |
| 2 | A **High-severity or Escalated** open ticket blocks all selling. Medium and Low open tickets do not. | "Which ticket states should stop sales and marketing contact? Is Medium + Pending also a blocker?" |
| 3 | **Enterprise** = 250+ employees or an open deal of $50k or more. Unknown size goes to Inside Sales. | "What is the official segment cut-off: employees, deal size or named accounts?" |
| 4 | **Onboarding** lasts 90 days after the *first* order. A renewal order does not restart it. | "How long does Customer Success own a new account, and does an upsell restart onboarding?" |
| 5 | **Lapsed** starts the day after contract end, with no grace period. Win-back priority drops after 30 and 90 days. | "Is there a grace period, and when do we stop trying to win back a customer?" |
| 6 | A rep's **Qualified** status counts as SQL only if the lead was touched in the last 90 days. | "Does a rep qualification expire?" |
| 7 | After a loss there is a **90-day cool-off** before Reactivation reaches out. | "How soon may we contact a lost prospect again?" |
| 8 | On a duplicate merge the **oldest record keeps source and created date** (first-touch attribution), and the newest non-blank value wins for status, owner and contact fields. | "Is lead-source attribution first-touch or last-touch?" |
| 9 | Slash dates are **DD/MM/YYYY**. | "Which regional settings does the CRM export use?" |
