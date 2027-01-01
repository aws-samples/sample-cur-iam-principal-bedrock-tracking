"""v2.1: cost basis, currency, reconciliation, alert state, freshness and the
unattributed-spend workflow. All data is synthetic."""
import contextlib
import csv
import io
import json
import os
import tempfile
import unittest
from datetime import date, timedelta
from unittest import mock

from cost_governance import cli
from cost_governance.adapters import InputError, read_cur_csv
from cost_governance.alerts import slack_payload
from cost_governance.analysis import freshness, resolve_currency, suggested_mapping, summarize
from cost_governance.focus import focus_rows
from cost_governance.guardrails import evaluate, money
from cost_governance.identity import load_identity_map
from cost_governance.reconcile import load_reference, reconcile
from cost_governance.state import (classify, load_state, new_state, pending_notification,
                                   pending_retractions, save_state, update_state)
from tests.helpers import record, write_csv

FULL_HEADER = ["line_item_usage_start_date", "line_item_usage_type", "line_item_iam_principal",
               "line_item_usage_amount", "line_item_unblended_cost",
               "line_item_net_unblended_cost", "line_item_product_code",
               "line_item_line_item_type", "line_item_usage_account_id",
               "line_item_currency_code", "billing_period"]
ROLE = "arn:aws:sts::111122223333:assumed-role/AppRole/sess-1"
USER = "arn:aws:iam::444455556666:user/batch"


def cur_row(day, cost, principal=ROLE, net=None, line_type="Usage", account="111122223333",
            currency="USD", code="AmazonBedrock"):
    return [day + " 00:00:00.000", "SYNTHETIC-USAGE-TYPE", principal, "1", "%.2f" % cost,
            "%.2f" % (cost * 0.9 if net is None else net), code, line_type, account, currency,
            day[:7] + "-01"]


def days(start, n):
    d0 = date.fromisoformat(start)
    return [(d0 + timedelta(days=i)).isoformat() for i in range(n)]


class TmpDirTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = self._tmp.name

    def tearDown(self):
        self._tmp.cleanup()

    def path(self, name):
        return os.path.join(self.tmp, name)


class CostBasisTest(TmpDirTest):
    def test_net_basis_uses_net_column_and_keeps_both(self):
        p = write_csv(self.path("c.csv"), FULL_HEADER,
                      [cur_row("2026-11-01", 10.0), cur_row("2026-11-02", -2.0, net=-2.0,
                                                           line_type="Credit")])
        recs, stats = read_cur_csv(p, cost_basis="net")
        self.assertEqual([r["cost_usd"] for r in recs], [9.0, -2.0])
        self.assertEqual([r["unblended_cost"] for r in recs], [10.0, -2.0])
        self.assertEqual(stats["cost_basis"], "net")
        self.assertTrue(all(stats["columns"].values()))
        s = summarize(recs, cost_basis="net")
        self.assertEqual(s["cost_basis"]["unblended"], {"usage": 10.0, "adjustments": -2.0,
                                                         "total": 8.0})
        self.assertEqual(s["cost_basis"]["net_unblended"]["total"], 7.0)
        self.assertEqual(s["cost_basis"]["net_minus_unblended"], -1.0)
        self.assertEqual(s["billed_total_usd"], 7.0)

    def test_net_basis_requires_column(self):
        header = [c for c in FULL_HEADER if c != "line_item_net_unblended_cost"]
        p = write_csv(self.path("c.csv"), header, [["2026-11-01", "X", ROLE, "1", "1", "AmazonBedrock",
                                                    "Usage", "1", "USD", "2026-11-01"]])
        with self.assertRaisesRegex(InputError, "line_item_net_unblended_cost"):
            read_cur_csv(p, cost_basis="net")
        recs, _ = read_cur_csv(p)  # unblended still works
        self.assertIsNone(recs[0]["net_cost"])
        self.assertIsNone(summarize(recs)["cost_basis"]["net_unblended"])

    def test_blank_net_allowed_unless_net_basis(self):
        rows = [cur_row("2026-11-01", 10.0), cur_row("2026-11-02", 5.0)]
        rows[1][5] = ""  # Athena writes NULL sums as empty cells
        rows.append(cur_row("2026-11-02", 7.0, code="AWSOther"))
        rows[2][5] = "not-a-number"  # skipped rows are not parsed
        p = write_csv(self.path("c.csv"), FULL_HEADER, rows)
        recs, stats = read_cur_csv(p)
        self.assertEqual(stats["rows_without_net_cost"], 1)
        self.assertEqual([r["net_cost"] for r in recs], [9.0, None])
        self.assertIsNone(summarize(recs)["cost_basis"]["net_unblended"])
        with self.assertRaisesRegex(InputError, "empty value"):
            read_cur_csv(p, cost_basis="net")
        with contextlib.redirect_stdout(io.StringIO()):
            s = cli.run_pipeline(cur=p, out=self.path("out"))[0]
        self.assertTrue(any("empty line_item_net_unblended_cost" in w for w in s["warnings"]))

    def test_record_keeps_account_currency_and_period(self):
        p = write_csv(self.path("c.csv"), FULL_HEADER, [cur_row("2026-11-05", 1.0)])
        r = read_cur_csv(p)[0][0]
        self.assertEqual((r["account_id"], r["currency"], r["billing_period"]),
                         ("111122223333", "USD", "2026-11"))

    def test_bad_currency_and_period_rejected(self):
        for bad in (cur_row("2026-11-01", 1.0, currency="usd$"),
                    cur_row("2026-11-01", 1.0)[:-1] + ["Nov 2026"]):
            p = write_csv(self.path("c.csv"), FULL_HEADER, [bad])
            with self.assertRaises(InputError):
                read_cur_csv(p)


class CurrencyTest(unittest.TestCase):
    def test_mixed_currencies_refused(self):
        with self.assertRaisesRegex(InputError, "more than one currency"):
            resolve_currency([record(currency="USD"), record(currency="EUR")])

    def test_partly_missing_currency_refused(self):
        with self.assertRaises(InputError):
            resolve_currency([record(currency="USD"), record(currency="")])

    def test_assumed_usd_is_warned(self):
        s = summarize([record(currency="")])
        self.assertEqual((s["currency"], s["currency_source"]), ("USD", "assumed"))
        self.assertTrue(any("line_item_currency_code" in w for w in s["warnings"]))

    def test_exported_currency_not_warned(self):
        s = summarize([record(currency="EUR")])
        self.assertEqual((s["currency"], s["currency_source"]), ("EUR", "export"))
        self.assertFalse(any("currency" in w for w in s["warnings"]))

    def test_additive_claude_code_with_non_usd_cur_refused(self):
        with self.assertRaisesRegex(InputError, "same currency"):
            resolve_currency([record(currency="EUR"),
                              record(source="claude_code", additive=True, currency="USD")])

    def test_messages_use_export_currency(self):
        self.assertEqual(money(1234.5), "$1234.50")
        self.assertEqual(money(-3, "EUR"), "EUR -3.00")
        recs = [record(date=d, cost=10.0, currency="EUR") for d in days("2026-11-01", 3)]
        alerts = evaluate(recs, {"platform": 20.0}, "EUR")
        self.assertTrue(alerts)
        self.assertTrue(all("EUR" in a["message"] and "$" not in a["message"] for a in alerts))


class FreshnessTest(unittest.TestCase):
    def test_data_through_and_teams_behind(self):
        recs = [record(date="2026-11-03", team="a"), record(date="2026-11-05", team="b"),
                record(date="2026-11-04", team="(unattributed)"),
                record(date="2026-11-06", team="a", is_usage=False, cost=-1.0)]
        f = freshness(recs, "2026-11-07T00:00:00Z")
        self.assertEqual(f["data_through"], "2026-11-05")  # credits do not count as data
        self.assertEqual(f["team_data_through"]["a"], "2026-11-03")
        self.assertEqual(f["teams_behind"], ["a"])  # "(unattributed)" is not a team
        self.assertEqual(f["generated_at"], "2026-11-07T00:00:00Z")


class UnattributedWorkflowTest(TmpDirTest):
    def test_suggested_keys(self):
        self.assertEqual(suggested_mapping(ROLE)[0], "arn:aws:iam::111122223333:role/AppRole")
        self.assertIn("sess-1", suggested_mapping(ROLE)[1])
        self.assertEqual(suggested_mapping(USER)[0], USER)
        self.assertEqual(suggested_mapping("")[0], "")
        self.assertEqual(suggested_mapping("someone")[0], "someone")

    def test_table_and_csv_group_sessions_and_load_as_identity_map(self):
        un = "(unattributed)"
        recs = [record(principal=ROLE, team=un, cost=5.0, account_id="111122223333"),
                record(principal=ROLE.replace("sess-1", "sess-2"), team=un, cost=3.0,
                       date="2026-11-02", account_id="111122223333"),
                record(principal=USER, team=un, cost=1.0),
                record(principal="", team=un, cost=0.5),
                record(principal="mapped", team="platform", cost=100.0)]
        s = summarize(recs)
        rows = s["unattributed_principals"]
        self.assertEqual([r["amount"] for r in rows], [5.0, 3.0, 1.0, 0.5])
        self.assertEqual(rows[2]["account_id"], "444455556666")  # from the ARN
        self.assertEqual(round(sum(r["share_of_unattributed_pct"] for r in rows)), 100)
        out = self.path("unmapped.csv")
        self.assertEqual(cli.write_unmapped(rows, out, "USD"), 2)  # no-principal row skipped
        with open(out, newline="", encoding="utf-8") as fh:
            got = list(csv.DictReader(fh))
        self.assertEqual(got[0]["principal_id"], "arn:aws:iam::111122223333:role/AppRole")
        self.assertEqual(float(got[0]["amount"]), 8.0)
        self.assertIn("sess-2", got[0]["observed_principals"])
        # Filling in team makes the file a valid identity map.
        for g in got:
            g["team"] = "data"
        filled = write_csv(self.path("filled.csv"), list(got[0]), [list(g.values()) for g in got])
        self.assertTrue(load_identity_map(filled))


class ReconcileTest(TmpDirTest):
    REF_HEADER = ["billing_period", "line_item_usage_account_id", "line_item_currency_code",
                  "line_item_line_item_type", "unblended_cost", "net_unblended_cost"]

    def setUp(self):
        super().setUp()
        p = write_csv(self.path("c.csv"), FULL_HEADER,
                      [cur_row("2026-11-01", 10.0), cur_row("2026-11-02", 5.0),
                       cur_row("2026-11-02", -1.0, net=-1.0, line_type="Credit")])
        self.recs, self.stats = read_cur_csv(p)

    def ref(self, rows, header=None):
        return load_reference(write_csv(self.path("ref.csv"), header or self.REF_HEADER, rows))

    def test_match(self):
        res = reconcile(self.recs, self.ref([
            ["2026-11-01", "111122223333", "USD", "Usage", "15.00", "13.50"],
            ["2026-11-01", "111122223333", "usd", "Credit", "-1", "-1"]]), self.stats["columns"])
        self.assertEqual(res["status"], "match")
        self.assertTrue(res["compared_net"])
        self.assertEqual(res["compared_by"], ["billing_period", "line_item_type", "account_id",
                                              "currency"])

    def test_differences_are_itemised(self):
        res = reconcile(self.recs, self.ref([
            ["2026-11", "111122223333", "USD", "Usage", "15.01", "13.50"],
            ["2026-11", "111122223333", "USD", "Tax", "2", "2"]]), self.stats["columns"])
        status = {ln["line_item_type"]: ln["status"] for ln in res["lines"]}
        self.assertEqual(status, {"Usage": "amount_differs", "Tax": "missing_from_export",
                                  "Credit": "missing_from_reference"})
        self.assertEqual(res["difference_count"], 3)
        self.assertTrue(all(ln["explanation"] for ln in res["lines"]))

    def test_net_difference_detected(self):
        res = reconcile(self.recs, self.ref([
            ["2026-11", "111122223333", "USD", "Usage", "15", "14"],
            ["2026-11", "111122223333", "USD", "Credit", "-1", "-1"]]), self.stats["columns"])
        self.assertEqual(res["difference_count"], 1)

    def test_dimensions_missing_from_export_not_compared(self):
        cols = dict(self.stats["columns"], usage_account_id=False, line_item_type=False)
        res = reconcile(self.recs, self.ref([
            ["2026-11", "999999999999", "USD", "Usage", "14", "12.5"]]), cols)
        self.assertEqual(res["status"], "match")
        self.assertEqual(set(res["not_compared"]), {"account_id", "line_item_type"})

    def test_blank_net_values_disable_net_comparison(self):
        res = reconcile(self.recs, self.ref([
            ["2026-11", "111122223333", "USD", "Usage", "15", ""],
            ["2026-11", "111122223333", "USD", "Credit", "-1", "-1"]]), self.stats["columns"])
        self.assertEqual(res["status"], "match")
        self.assertFalse(res["compared_net"])
        self.assertIn("net_unblended_cost", res["not_compared"])

    def test_export_without_billing_period_refused(self):
        cols = dict(self.stats["columns"], billing_period=False)
        with self.assertRaisesRegex(InputError, "billing_period"):
            reconcile(self.recs, self.ref([["2026-11", "1", "USD", "Usage", "1", "1"]]), cols)

    def test_empty_or_malformed_reference_refused(self):
        with self.assertRaisesRegex(InputError, "no rows"):
            self.ref([])
        with self.assertRaises(InputError):
            self.ref([["2026-11", "x"]], header=["billing_period", "unblended_cost"])

    def test_reconcile_without_cur_refused(self):
        cc = write_csv(self.path("cc.csv"), ["date", "user_id", "model", "input_tokens",
                                             "output_tokens", "cost_usd"],
                       [["2026-11-01", "a", "m", "1", "1", "1"]])
        ref = write_csv(self.path("r.csv"), self.REF_HEADER,
                        [["2026-11", "1", "USD", "Usage", "1", "1"]])
        with self.assertRaisesRegex(InputError, "--reconcile needs --cur"):
            cli.run_pipeline(claude_code=cc, reference=ref, out=self.path("out"))


def anomaly_records(spike_day_cost=100.0):
    """Eight days of $1/day with a spike on day 8 (2026-11-08)."""
    d = days("2026-11-01", 8)
    return [record(date=x, cost=1.0) for x in d[:-1]] + [record(date=d[-1], cost=spike_day_cost)]


class AlertStateTest(TmpDirTest):
    def run_once(self, state, recs, budgets=None, now="2026-11-09T00:00:00Z"):
        from cost_governance.guardrails import data_days
        alerts = evaluate(recs, budgets or {})
        dates = sorted(r["date"] for r in recs)
        retracted = classify(alerts, state, dates[0], dates[-1], data_days(recs))
        pending = pending_notification(alerts, state)
        update_state(state, alerts, retracted, now)
        return alerts, retracted, pending

    def test_new_then_previously_reported(self):
        state = new_state()
        alerts, retracted, pending = self.run_once(state, anomaly_records())
        self.assertEqual([a["alert_id"] for a in alerts], ["anomaly:platform:2026-11-08"])
        self.assertEqual(alerts[0]["status"], "new")
        self.assertEqual((retracted, len(pending)), ([], 1))
        alerts, retracted, pending = self.run_once(state, anomaly_records())
        self.assertEqual(alerts[0]["status"], "previously_reported")
        self.assertEqual(len(pending), 1)  # never posted, so still pending
        update_state(state, alerts, [], "t", notified_ids=["anomaly:platform:2026-11-08"])
        self.assertEqual(pending_notification(alerts, state), [])

    def test_cur_revision_retracts_then_reappearance_is_new(self):
        state = new_state()
        alerts, _, _ = self.run_once(state, anomaly_records())
        update_state(state, alerts, [], "t0", notified_ids=[alerts[0]["alert_id"]])
        alerts, retracted, _ = self.run_once(state, anomaly_records(spike_day_cost=1.5))
        self.assertEqual(alerts, [])
        self.assertEqual([r["alert_id"] for r in retracted], ["anomaly:platform:2026-11-08"])
        self.assertEqual(len(pending_retractions(state)), 1)
        update_state(state, [], [], "t1", retraction_ids=["anomaly:platform:2026-11-08"])
        self.assertEqual(pending_retractions(state), [])
        # Not retracted twice.
        self.assertEqual(self.run_once(state, anomaly_records(spike_day_cost=1.5))[1], [])
        # The condition returns: a fresh alert, pending again.
        alerts, _, pending = self.run_once(state, anomaly_records())
        self.assertEqual(alerts[0]["status"], "new")
        self.assertEqual(len(pending), 1)
        self.assertNotIn("retracted_at", state["alerts"]["anomaly:platform:2026-11-08"])

    def test_alert_outside_window_is_not_retracted(self):
        state = new_state()
        self.run_once(state, anomaly_records())
        # Export window moved on: the spike day is now too close to the start to evaluate.
        later = [record(date=x, cost=1.0) for x in days("2026-11-05", 10)]
        self.assertEqual(self.run_once(state, later)[1], [])
        later = [record(date=x, cost=1.0) for x in days("2026-11-10", 10)]
        self.assertEqual(self.run_once(state, later)[1], [])

    def test_forecast_superseded_or_month_over_not_retracted(self):
        state = new_state()
        recs = [record(date=x, cost=10.0) for x in days("2026-11-01", 5)]
        alerts, _, _ = self.run_once(state, recs, {"platform": 100.0})
        self.assertIn("forecast:platform:2026-11", {a["alert_id"] for a in alerts})
        crossed = recs + [record(date=x, cost=10.0) for x in days("2026-11-06", 6)]
        alerts, retracted, _ = self.run_once(state, crossed, {"platform": 100.0})
        self.assertIn("budget:platform:2026-11:100", {a["alert_id"] for a in alerts})
        self.assertEqual(retracted, [])
        state = new_state()
        self.run_once(state, recs, {"platform": 100.0})
        month = recs + [record(date=x, cost=1.0) for x in days("2026-11-06", 25)]
        self.assertEqual(self.run_once(state, month, {"platform": 100.0})[1], [])

    def test_forecast_never_retracted_or_reposted(self):
        state = new_state()
        recs = [record(date=x, cost=10.0) for x in days("2026-11-01", 5)]
        alerts, _, _ = self.run_once(state, recs, {"platform": 200.0})
        self.assertEqual([a["alert_id"] for a in alerts], ["forecast:platform:2026-11"])
        update_state(state, alerts, [], "t", notified_ids=["forecast:platform:2026-11"])
        slower = recs + [record(date="2026-11-06", cost=0.0)]
        slower += [record(date=x, cost=1.0) for x in days("2026-11-07", 5)]
        alerts, retracted, _ = self.run_once(state, slower, {"platform": 200.0})
        self.assertEqual((alerts, retracted), ([], []))  # off pace: left alone
        faster = slower + [record(date="2026-11-12", cost=200.0)]
        alerts, _, pending = self.run_once(state, faster, {"platform": 400.0})
        forecast = [a for a in alerts if a["type"] == "forecast"]
        self.assertEqual(forecast[0]["status"], "previously_reported")
        self.assertNotIn(forecast[0], pending)  # back on pace: not posted again

    def test_period_comes_from_billed_usage_not_claude_code(self):
        from cost_governance.guardrails import data_days
        state = new_state()
        october = [record(date=x, cost=10.0) for x in days("2026-10-01", 31)]
        alerts = evaluate(october, {"platform": 400.0})
        classify(alerts, state, "2026-10-01", "2026-10-31", data_days(october))
        update_state(state, alerts, [], "t")
        # Next run: rolling CUR window from 10-17; Claude Code telemetry from 10-01
        # is not billed and must not make October look complete.
        window = [r for r in october if r["date"] >= "2026-10-17"]
        window += [record(date="2026-10-01", source="claude_code", additive=False)]
        billed = sorted(data_days(window))
        self.assertEqual(billed[0], "2026-10-17")
        self.assertEqual(classify(evaluate(window, {"platform": 400.0}), state, billed[0],
                                  billed[-1], billed), [])

    def test_load_missing_malformed_and_save_atomic(self):
        p = self.path("state.json")
        self.assertEqual(load_state(p), new_state())
        for bad in ("{not json", json.dumps({"version": 99, "alerts": {}}),
                    json.dumps({"version": 1, "alerts": {"a": 1}}), json.dumps([])):
            with open(p, "w", encoding="utf-8") as fh:
                fh.write(bad)
            with self.assertRaises(InputError):
                load_state(p)
        edited = {"version": 1, "alerts": {
            "anomaly:a:2026-11-05x": {"alert_date": "2026-11-05x", "type": "anomaly"},
            "anomaly:a:2026-11-31": {"alert_date": "2026-11-31", "type": "anomaly"},
            "budget:a": {"alert_date": 5, "type": "budget", "month": 7},
            "budget:b": {"alert_date": "2026-11-05", "type": "budget", "month": ["x"]}}}
        self.assertEqual(classify([], edited, "2026-11-01", "2026-11-30",
                                  days("2026-11-01", 30)),
                         [{"alert_id": "budget:b", "alert_date": "2026-11-05",
                           "last_message": ""}])  # tolerated, never a crash
        state = new_state()
        state["alerts"]["x"] = {"alert_date": "2026-11-01"}
        save_state(state, p)
        self.assertEqual(load_state(p), state)
        with mock.patch("cost_governance.state.json.dump", side_effect=RuntimeError("boom")):
            with self.assertRaises(RuntimeError):
                save_state(new_state(), p)
        self.assertEqual(load_state(p), state)  # previous file intact
        self.assertEqual(os.listdir(self.tmp), ["state.json"])  # temp file removed


class SlackPayloadTest(unittest.TestCase):
    def test_data_through_and_retractions(self):
        text = slack_payload([{"severity": "warning", "message": "m1"}], "lbl",
                             data_through="2026-11-08",
                             retractions=[{"alert_id": "a", "last_message": "old <!here>"}])["text"]
        self.assertIn("1 alert(s), 1 retraction(s), data through 2026-11-08", text)
        self.assertIn("[retracted] no longer holds with the current data: old &lt;!here&gt;", text)
        self.assertIn("0 alert(s), 1 retraction(s)", slack_payload([], "l", retractions=[
            {"alert_id": "a", "last_message": "x"}])["text"])

    def test_retraction_overflow_and_fallback(self):
        many = [{"alert_id": "id%d" % i, "last_message": ""} for i in range(30)]
        text = slack_payload([], "lbl", retractions=many)["text"]
        self.assertIn("data: id0", text)
        self.assertIn("...and 5 more retraction(s)", text)


class CliStateFlowTest(TmpDirTest):
    URL = "https://hooks.slack.com/services/T000/B000/XXXX"  # synthetic

    def setUp(self):
        super().setUp()
        rows = [cur_row(d, 1.0) for d in days("2026-11-01", 7)] + [cur_row("2026-11-08", 100.0)]
        self.cur = write_csv(self.path("cur.csv"), FULL_HEADER, rows)
        self.state = self.path("state.json")

    def main(self, cur=None, fail=False):
        sent = []

        def fake_send(alerts, url, label, **kw):
            if fail:
                raise RuntimeError("Slack webhook returned HTTP 500")
            sent.append(([a["alert_id"] for a in alerts],
                         [r["alert_id"] for r in kw.get("retractions", ())]))
        with mock.patch("cost_governance.cli.send_slack", fake_send), \
                contextlib.redirect_stdout(io.StringIO()), \
                contextlib.redirect_stderr(io.StringIO()):
            rc = cli.main(["report", "--cur", cur or self.cur, "--state-file", self.state,
                           "--slack-webhook", self.URL, "--out", self.path("out")])
        return rc, sent

    def test_posts_once_then_retraction_once(self):
        self.assertEqual(self.main(fail=True)[0], 3)  # failed post: nothing marked notified
        rc, sent = self.main()
        self.assertEqual((rc, sent), (0, [(["anomaly:(unattributed):2026-11-08"], [])]))
        self.assertEqual(self.main(), (0, []))  # nothing new: no post
        rows = [cur_row(d, 1.0) for d in days("2026-11-01", 8)]
        revised = write_csv(self.path("cur2.csv"), FULL_HEADER, rows)
        self.assertEqual(self.main(revised), (0, [([], ["anomaly:(unattributed):2026-11-08"])]))
        self.assertEqual(self.main(revised), (0, []))
        with open(self.path("out/summary.json"), encoding="utf-8") as fh:
            summary = json.load(fh)["summary"]
        self.assertNotIn("_state", summary)
        self.assertEqual(summary["freshness"]["data_through"], "2026-11-08")


class FocusV21Test(unittest.TestCase):
    def test_sub_account_net_and_period(self):
        rows = list(focus_rows([record(account_id="111122223333", net_cost=0.9, unblended_cost=1.0,
                                  cost=0.9, currency="EUR", billing_period="2026-10",
                                  date="2026-11-01")]))
        r = rows[0]
        self.assertEqual(r["SubAccountId"], "111122223333")
        self.assertEqual(r["BilledCost"], "1")  # always unblended, whatever the basis
        self.assertEqual(r["x_NetUnblendedCost"], "0.9")
        self.assertEqual(r["BillingCurrency"], "EUR")
        self.assertTrue(r["BillingPeriodStart"].startswith("2026-10-01"))


class ReportCurrencyTest(unittest.TestCase):
    def test_claude_code_section_stays_usd_with_eur_cur(self):
        from cost_governance.report import render_html
        recs = [record(currency="EUR", cost=10.0),
                record(source="claude_code", additive=False, cost=4.0, currency="USD",
                       model="m", input_tokens=1, output_tokens=1, session_id="s")]
        s = summarize(recs)
        html = render_html(s, [], [])
        cc = html[html.index("Claude Code"):]
        self.assertIn("$4.00", cc)
        self.assertNotIn("EUR 4.00", html)
        self.assertIn("EUR 10.00", html)


class UnattributedReportLayoutTest(unittest.TestCase):
    def test_principal_and_action_escaped_in_own_rows(self):
        from cost_governance.report import render_html
        evil = "arn:aws:sts::111122223333:assumed-role/R/<script>x</script>\u202e"
        s = summarize([record(principal=evil, team="(unattributed)", cost=2.0)])
        html = render_html(s, [], [])
        section = html[html.index("Unattributed spend: what to map"):]
        self.assertNotIn("<script>", section)
        self.assertNotIn("\u202e", section)
        self.assertIn("&lt;script&gt;", section)
        self.assertIn('<tr class="action"><td colspan="6">Map the role', section)
        self.assertIn("arn:aws:iam::111122223333:role/R", section)


class DemoV21Test(TmpDirTest):
    def test_demo_reconciles_and_writes_unmapped(self):
        with contextlib.redirect_stdout(io.StringIO()), \
                contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(cli.main(["demo", "--out", self.tmp]), 0)
        with open(self.path("summary.json"), encoding="utf-8") as fh:
            s = json.load(fh)["summary"]
        self.assertEqual(s["reconciliation"]["status"], "match")
        self.assertEqual(s["currency_source"], "export")
        self.assertEqual(s["unmapped_suggestions"], 1)
        self.assertTrue(os.path.exists(self.path("unmapped_principals.csv")))


if __name__ == "__main__":
    unittest.main()
