import json
import os
import tempfile
import unittest
from datetime import date, timedelta

from cost_governance.adapters import InputError
from cost_governance.guardrails import (budget_status, evaluate_anomalies, evaluate_budgets,
                                        load_budgets)
from tests.helpers import record


def _days(start, n, cost, team="platform"):
    d0 = date.fromisoformat(start)
    return [record(date=(d0 + timedelta(days=i)).isoformat(), cost=cost, team=team) for i in range(n)]


class MonthlyBudgetTest(unittest.TestCase):
    def test_thresholds_and_crossing_dates(self):
        recs = [record("2026-11-01", 400), record("2026-11-05", 150),
                record("2026-11-10", 300), record("2026-11-20", 200)]
        alerts = evaluate_budgets(recs, {"platform": 1000})
        got = {(a["threshold_pct"], a["crossed_on"], a["severity"]) for a in alerts}
        self.assertEqual(got, {(50, "2026-11-05", "info"), (80, "2026-11-10", "warning"),
                               (100, "2026-11-20", "critical")})
        self.assertTrue(all(a["month_spend_usd"] == 1050 for a in alerts))

    def test_threshold_is_inclusive(self):
        alerts = evaluate_budgets([record("2026-11-01", 500)], {"platform": 1000})
        self.assertEqual([a["threshold_pct"] for a in alerts], [50])

    def test_evaluated_per_calendar_month(self):
        # $1,200 across two months never reaches 100% of a $1,000 monthly budget.
        recs = [record("2026-10-31", 600), record("2026-11-01", 600)]
        alerts = evaluate_budgets(recs, {"platform": 1000})
        self.assertEqual({(a["month"], a["threshold_pct"]) for a in alerts},
                         {("2026-10", 50), ("2026-11", 50)})

    def test_month_resets_running_total(self):
        recs = [record("2026-10-15", 900), record("2026-11-01", 100)]
        alerts = evaluate_budgets(recs, {"platform": 1000})
        self.assertFalse(any(a["month"] == "2026-11" for a in alerts))

    def test_non_additive_claude_code_excluded(self):
        recs = [record("2026-11-01", 400),
                record("2026-11-01", 600, additive=False, source="claude_code")]
        alerts = evaluate_budgets(recs, {"platform": 1000})
        self.assertEqual([a["threshold_pct"] for a in alerts], [])

    def test_team_without_budget_gets_no_budget_alert(self):
        self.assertEqual(evaluate_budgets([record("2026-11-01", 5000, team="other")],
                                          {"platform": 1000}), [])

    def test_budget_status_rows(self):
        rows = budget_status([record("2026-11-01", 250), record("2026-11-02", 10, team="x")],
                             {"platform": 1000})
        # Data covers Nov 1-2 of 30 days: linear projection 250 / 2 * 30.
        self.assertEqual(rows[0], {"team": "platform", "month": "2026-11", "spend_usd": 250,
                                   "budget_usd": 1000, "pct_of_budget": 25.0,
                                   "projected_month_end_usd": 3750.0,
                                   "projected_pct_of_budget": 375.0})
        self.assertIsNone(rows[1]["budget_usd"])


class LoadBudgetsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()

    def _write(self, payload):
        path = os.path.join(self.tmp.name, "b.json")
        with open(path, "w") as fh:
            fh.write(payload)
        return path

    def tearDown(self):
        self.tmp.cleanup()

    def test_valid(self):
        self.assertEqual(load_budgets(self._write('{"a": 100, "b": 2.5}')), {"a": 100.0, "b": 2.5})

    def test_rejects_bad_values(self):
        for payload in ('{"a": -1}', '{"a": "100"}', '{"a": true}', '[1, 2]', '{bad json'):
            with self.assertRaises(InputError, msg=payload):
                load_budgets(self._write(payload))


class AnomalyTest(unittest.TestCase):
    def test_spike_over_2x_and_25_fires(self):
        recs = _days("2026-11-01", 7, 20) + [record("2026-11-08", 45)]
        alerts = evaluate_anomalies(recs)
        self.assertEqual(len(alerts), 1)
        a = alerts[0]
        self.assertEqual((a["team"], a["date"], a["trailing_7d_avg_usd"], a["multiple"]),
                         ("platform", "2026-11-08", 20.0, 2.2))

    def test_exactly_2x_does_not_fire(self):
        recs = _days("2026-11-01", 7, 20) + [record("2026-11-08", 40)]
        self.assertEqual(evaluate_anomalies(recs), [])

    def test_small_spike_under_25_does_not_fire(self):
        recs = _days("2026-11-01", 7, 5) + [record("2026-11-08", 24.99)]
        self.assertEqual(evaluate_anomalies(recs), [])

    def test_first_seven_days_not_evaluated(self):
        recs = [record("2026-11-01", 1), record("2026-11-02", 500)]
        self.assertEqual(evaluate_anomalies(recs), [])

    def test_team_days_without_rows_count_as_zero(self):
        # Team "a" keeps every day present in the data; team "b" spends every other day.
        recs = _days("2026-11-01", 8, 1, team="a")
        recs += [record("2026-11-%02d" % d, 30, team="b") for d in (1, 3, 5, 7)]
        recs += [record("2026-11-08", 40, team="b")]
        alerts = evaluate_anomalies(recs)
        self.assertEqual([(a["team"], a["date"]) for a in alerts], [("b", "2026-11-08")])
        self.assertEqual(alerts[0]["trailing_7d_avg_usd"], round(120 / 7, 2))

    def test_anomalies_are_per_team(self):
        recs = (_days("2026-11-01", 8, 20, team="a") + _days("2026-11-01", 7, 20, team="b")
                + [record("2026-11-08", 100, team="b")])
        alerts = evaluate_anomalies(recs)
        self.assertEqual([a["team"] for a in alerts], ["b"])

    def test_unattributed_spend_is_monitored(self):
        recs = _days("2026-11-01", 7, 1, team="(unattributed)") + [
            record("2026-11-08", 80, team="(unattributed)")]
        self.assertEqual([a["team"] for a in evaluate_anomalies(recs)], ["(unattributed)"])

    def test_non_additive_records_ignored(self):
        recs = _days("2026-11-01", 7, 20) + [
            record("2026-11-08", 500, additive=False, source="claude_code")]
        self.assertEqual(evaluate_anomalies(recs), [])

    def test_alerts_serialize_to_json(self):
        recs = _days("2026-11-01", 7, 20) + [record("2026-11-08", 45)]
        json.dumps(evaluate_anomalies(recs) + evaluate_budgets(recs, {"platform": 10}))


if __name__ == "__main__":
    unittest.main()
