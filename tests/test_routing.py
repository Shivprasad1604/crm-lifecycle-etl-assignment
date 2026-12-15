"""Routing rules: one test per stage, plus the precedence collisions that matter."""
import copy
import unittest

from helpers import CFG, act, d, lead, opp, order, route, ticket
from crm_etl.config import RuleConfigError, validate
from crm_etl.engine import evaluate
from crm_etl.scoring import score_activities
from helpers import TODAY


class Stages(unittest.TestCase):
    def assertRoute(self, r, stage, team, priority=None):
        self.assertEqual((r["stage"], r["team"]), (stage, team), r["reason"])
        if priority:
            self.assertEqual(r["priority"], priority)

    def test_customer_with_escalated_ticket_goes_to_service(self):
        r = route(orders=[order(200)], tickets=[ticket("Escalated", "Medium")])
        self.assertRoute(r, "Customer - Support Escalation", "Service", "P1")
        self.assertEqual(r["contact_policy"], "DO_NOT_MARKET")

    def test_closed_or_low_ticket_does_not_trigger_service(self):
        r = route(orders=[order(200)], tickets=[ticket("Closed", "High"), ticket("Open", "Low")])
        self.assertNotEqual(r["team"], "Service")

    def test_renewal_window_with_priority_by_days_left(self):
        self.assertRoute(route(orders=[order(345, ends_in=20)]), "Customer - Renewal Due", "Renewals", "P1")
        self.assertRoute(route(orders=[order(310, ends_in=55)]), "Customer - Renewal Due", "Renewals", "P2")
        self.assertRoute(route(orders=[order(280, ends_in=85)]), "Customer - Renewal Due", "Renewals", "P3")

    def test_lapsed_customer_goes_to_win_back(self):
        self.assertRoute(route(orders=[order(400, ends_in=-35)]), "Customer - Lapsed", "Win-back", "P2")

    def test_renewal_order_clears_the_lapse(self):
        r = route(orders=[order(400, ends_in=-35), order(30)])
        self.assertRoute(r, "Customer - Active", "Account Management")

    def test_new_customer_goes_to_onboarding(self):
        self.assertRoute(route(orders=[order(10)]), "Customer - Onboarding",
                         "Customer Success (Onboarding)", "P1")
        self.assertRoute(route(orders=[order(60)]), "Customer - Onboarding",
                         "Customer Success (Onboarding)", "P2")

    def test_established_customer_goes_to_account_management(self):
        self.assertRoute(route(orders=[order(150)]), "Customer - Active", "Account Management", "P3")

    def test_open_opportunity_routes_by_segment(self):
        self.assertRoute(route(lead(company_size=40), opps=[opp("Proposal", 15000)]), "Opportunity",
                         "Inside Sales", "P2")
        self.assertRoute(route(lead(company_size=1200), opps=[opp("Negotiation")]), "Opportunity",
                         "Enterprise Sales", "P1")

    def test_big_deal_makes_a_small_company_enterprise(self):
        self.assertEqual(route(lead(company_size=40), opps=[opp("Qualification", 90000)])["team"],
                         "Enterprise Sales")

    def test_hot_score_is_sql(self):
        acts = [act("demo_request", 2), act("meeting", 3), act("form_submit", 5)]
        r = route(acts=acts)
        self.assertRoute(r, "SQL", "Inside Sales", "P1")
        self.assertGreaterEqual(r["score"], 60)

    def test_rep_qualified_and_recent_is_sql(self):
        self.assertRoute(route(lead(lead_status="Qualified")), "SQL", "Inside Sales", "P2")

    def test_rep_qualified_but_silent_for_months_is_dormant(self):
        self.assertRoute(route(lead(lead_status="Qualified", created_date=d(200))), "Dormant", "Reactivation")

    def test_disqualified_beats_a_good_score(self):
        r = route(lead(lead_status="Disqualified"), acts=[act("demo_request", 1), act("meeting", 1)])
        self.assertRoute(r, "Disqualified", "Marketing Nurture", "P4")
        self.assertEqual(r["contact_policy"], "DO_NOT_SELL")
        self.assertIn("Inside Sales", r["cc_teams"])  # SQL was shadowed and is flagged

    def test_lost_with_cool_off(self):
        self.assertRoute(route(opps=[opp("Closed Lost", close_in=-120)]), "Lost", "Reactivation", "P3")
        self.assertRoute(route(opps=[opp("Closed Lost", close_in=-10)]), "Lost", "Reactivation", "P4")

    def test_engaged_is_mql(self):
        r = route(acts=[act("form_submit", 1), act("meeting", 2)])  # ~34 points
        self.assertRoute(r, "MQL", "Inside Sales")
        self.assertTrue(30 <= r["score"] < 60)

    def test_working_lead_stays_with_sales(self):
        self.assertRoute(route(lead(lead_status="Working")), "MQL", "Inside Sales")

    def test_quiet_lead_is_dormant_and_fresh_lead_is_subscriber(self):
        self.assertRoute(route(lead(created_date=d(150))), "Dormant", "Reactivation")
        self.assertRoute(route(lead(created_date=d(2))), "Subscriber", "Marketing Nurture", "P2")


class Precedence(unittest.TestCase):
    def test_escalation_beats_renewal_and_renewals_is_cc(self):
        r = route(orders=[order(345, ends_in=20)], tickets=[ticket("Open", "High")])
        self.assertEqual(r["team"], "Service")
        self.assertEqual(r["cc_teams"], ["Renewals"])

    def test_escalation_beats_lapse_and_win_back_is_cc(self):
        r = route(orders=[order(435, ends_in=-70)], tickets=[ticket("Escalated", "High")])
        self.assertEqual((r["team"], r["cc_teams"]), ("Service", ["Win-back"]))

    def test_customer_with_open_opp_stays_with_account_management(self):
        r = route(orders=[order(150)], opps=[opp("Proposal")])
        self.assertEqual((r["stage"], r["priority"]), ("Customer - Active", "P2"))

    def test_every_lead_gets_exactly_one_owner_and_a_reason(self):
        r = route()
        owners = [t for t in r["trace"] if t["outcome"] == "OWNER"]
        self.assertEqual(len(owners), 1)
        self.assertTrue(r["reason"] and "n/a" not in r["reason"])
        self.assertEqual(r["respond_by"], str(TODAY + __import__("datetime").timedelta(days=CFG["sla_days"][r["priority"]])))


class RuleChange(unittest.TestCase):
    def test_threshold_is_config_not_code(self):
        # ~62 points and no demo request (a recent demo would make it SQL under both rulebooks)
        acts = [act("meeting", 0), act("meeting", 1), act("form_submit", 0), act("call", 5)]
        v1 = route(acts=acts)
        cfg2 = copy.deepcopy(CFG)
        cfg2["params"]["sql_threshold"] = 70
        v2 = route(acts=acts, cfg=cfg2)
        self.assertTrue(60 <= v1["score"] < 70)
        self.assertEqual((v1["stage"], v2["stage"]), ("SQL", "MQL"))


class Engine(unittest.TestCase):
    def test_null_never_matches(self):
        self.assertFalse(evaluate({"fact": "x", "op": "<=", "value": 14}, {"x": None}, {})[0])

    def test_params_and_explanations(self):
        ok, why = evaluate({"fact": "score", "op": ">=", "value": "$t"}, {"score": 42}, {"t": 60})
        self.assertFalse(ok)
        self.assertIn("actual: 42", why)

    def test_bad_rulebooks_are_rejected(self):
        for mutate in (lambda c: c["rules"].pop(),                                   # no catch-all
                       lambda c: c["rules"][0].update(team="Sales Ninjas"),           # unknown team
                       lambda c: c["rules"][0]["when"]["all"][0].update(fact="vibes"),  # unknown fact
                       lambda c: c["rules"][1]["when"]["all"][2].update(value="$nope")):  # unknown param
            cfg = {k: v for k, v in copy.deepcopy(CFG).items() if not k.startswith("_")}
            mutate(cfg)
            with self.assertRaises(RuleConfigError):
                validate(cfg)


class Scoring(unittest.TestCase):
    sc = CFG["scoring"]

    def test_decay_halves_after_half_life(self):
        fresh, _ = score_activities([act("demo_request", 0)], TODAY, self.sc)
        old, _ = score_activities([act("demo_request", 30)], TODAY, self.sc)
        self.assertEqual((fresh, old), (30, 15))

    def test_caps_stop_spam(self):
        s, _ = score_activities([act("email_open", 0)] * 50, TODAY, self.sc)
        self.assertEqual(s, 9)

    def test_future_and_ancient_activity_ignored(self):
        s, _ = score_activities([act("demo_request", -5), act("demo_request", 400)], TODAY, self.sc)
        self.assertEqual(s, 0)

    def test_bounded(self):
        s, _ = score_activities([act(t, 0) for t in self.sc["weights"]] * 10, TODAY, self.sc)
        self.assertEqual(s, 100)


if __name__ == "__main__":
    unittest.main()
