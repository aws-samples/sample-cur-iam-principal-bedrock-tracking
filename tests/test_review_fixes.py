"""Regression tests for issues found in the v2 pre-publication review. Synthetic data only."""
import contextlib
import csv
import http.client
import io
import json
import os
import tempfile
import unittest
from unittest import mock

from cost_governance.adapters import InputError, read_claude_code_csv, read_cur_csv
from cost_governance.alerts import filter_alerts_since, slack_payload, validate_slack_webhook
from cost_governance.analysis import summarize
from cost_governance.cli import main, run_pipeline
from cost_governance.focus import decimal_text
from cost_governance.guardrails import (budget_status, data_gaps, evaluate_anomalies,
                                        evaluate_budgets, evaluate_forecast, load_budgets)
from cost_governance.identity import load_identity_map
from tests.helpers import CC_SAMPLE, CUR_HEADER, CUR_SAMPLE, IDENTITY_SAMPLE, record, write_csv

SSO = "arn:aws:sts::111122223333:assumed-role/AWSReservedSSO_Dev_abc/alice@example.com"
CUR_TYPED = CUR_HEADER + ["line_item_product_code", "line_item_line_item_type"]


def _quiet(fn, *args):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = fn(*args)
    return code, out.getvalue(), err.getvalue()


class TmpCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = self._tmp.name

    def tearDown(self):
        self._tmp.cleanup()

    def path(self, name):
        return os.path.join(self.tmp, name)


class SlackSecretTest(TmpCase):
    URL = "https://hooks.slack.com/services/T000/B000/SECRETTOKEN"

    def test_rejects_whitespace_control_chars_and_wrong_paths(self):
        for bad in (self.URL.replace("SECRETTOKEN", "SECRET TOKEN"), self.URL + "\n",
                    self.URL + "#frag", "https://hooks.slack.com/api/x",
                    "https://hooks.slack.com/services/x\x00y", "https://hooks.slack.com:abc/services/x"):
            with self.assertRaises(ValueError, msg=repr(bad)) as ctx:
                validate_slack_webhook(bad)
            self.assertNotIn("SECRET", str(ctx.exception))
        for good in (self.URL, "https://hooks.slack.com/triggers/T0/1/abc"):
            validate_slack_webhook(good)

    def test_unexpected_exception_never_leaks_url(self):
        budgets = self.path("b.json")
        with open(budgets, "w") as fh:
            fh.write('{"platform": 1}')
        boom = http.client.InvalidURL("bad url %s" % self.URL)
        with mock.patch("urllib.request.urlopen", side_effect=boom):
            code, out, err = _quiet(main, ["report", "--cur", CUR_SAMPLE, "--identity-map",
                                           IDENTITY_SAMPLE, "--budgets", budgets, "--out",
                                           self.tmp, "--slack-webhook", self.URL])
        self.assertEqual(code, 3)
        self.assertNotIn("SECRETTOKEN", out + err)
        self.assertIn("InvalidURL", err)

    def test_slack_text_escapes_mentions(self):
        text = slack_payload([{"severity": "info", "message": "<!channel> & <@U1>"}], "x")["text"]
        self.assertNotIn("<!channel>", text)
        self.assertIn("&lt;!channel&gt; &amp; &lt;@U1&gt;", text)


class NotifySinceTest(TmpCase):
    def test_filter(self):
        alerts = [{"alert_date": "2026-11-01"}, {"alert_date": "2026-11-20"}]
        self.assertEqual(filter_alerts_since(alerts, "2026-11-10"), [{"alert_date": "2026-11-20"}])

    def test_only_new_alerts_posted(self):
        budgets = self.path("b.json")
        with open(budgets, "w") as fh:
            fh.write('{"platform": 1}')
        url = "https://hooks.slack.com/services/T000/B000/XXXX"
        with mock.patch("cost_governance.cli.send_slack") as sender:
            code, _, _ = _quiet(main, ["report", "--cur", CUR_SAMPLE, "--identity-map",
                                       IDENTITY_SAMPLE, "--budgets", budgets, "--out", self.tmp,
                                       "--slack-webhook", url, "--notify-since", "2099-01-01"])
            self.assertEqual(code, 0)
            sender.assert_not_called()
            with open(self.path("alerts.jsonl")) as fh:
                self.assertGreater(len(fh.readlines()), 0)  # log still has everything
            _quiet(main, ["report", "--cur", CUR_SAMPLE, "--identity-map", IDENTITY_SAMPLE,
                          "--budgets", budgets, "--out", self.tmp, "--slack-webhook", url,
                          "--notify-since", "2026-11-01"])
            sender.assert_called_once()

    def test_requires_webhook_and_valid_date(self):
        for extra in (["--notify-since", "2026-11-01"],
                      ["--slack-webhook", "https://hooks.slack.com/services/a/b/c",
                       "--notify-since", "11/01/2026"]):
            with self.assertRaises(SystemExit):
                _quiet(main, ["report", "--cur", CUR_SAMPLE, "--out", self.tmp] + extra)


class CreditsTest(TmpCase):
    def test_credit_without_principal_is_an_adjustment_not_unattributed(self):
        path = write_csv(self.path("c.csv"), CUR_TYPED, [
            ["2026-11-01", "U", SSO, "1", "100", "AmazonBedrock", "Usage"],
            ["2026-11-01", "U", "", "0", "-40", "AmazonBedrock", "Credit"],
            ["2026-11-01", "U", "", "0", "3", "AmazonBedrock", "Tax"]])
        s, _, _ = run_pipeline(cur=path, identity_map=IDENTITY_SAMPLE, out=self.tmp)
        self.assertEqual((s["billed_total_usd"], s["usage_usd"], s["adjustments_usd"]),
                         (63.0, 100.0, -37.0))
        self.assertEqual((s["attributed_pct"], s["unattributed_pct"]), (100.0, 0.0))
        self.assertEqual(s["adjustments_by_type"], {"Tax": 3.0, "Credit": -40.0})
        self.assertNotIn("(unattributed)", s["by_team"])

    def test_discounted_usage_counts_as_usage(self):
        path = write_csv(self.path("c.csv"), CUR_TYPED,
                         [["2026-11-01", "U", SSO, "1", "10", "AmazonBedrock", "DiscountedUsage"]])
        records, _ = read_cur_csv(path)
        self.assertTrue(records[0]["is_usage"])

    def test_credits_do_not_affect_budgets_or_anomalies(self):
        recs = [record("2026-11-%02d" % d, 20) for d in range(1, 8)]
        recs.append(record("2026-11-05", -500, is_usage=False, line_item_type="Credit"))
        recs.append(record("2026-11-08", 26))
        self.assertEqual(evaluate_anomalies(recs), [])  # baseline is 20, not negative
        # Usage is $166: 55% of $300. Counting the -$500 credit would show no alert at all.
        self.assertEqual([a["threshold_pct"] for a in evaluate_budgets(recs, {"platform": 300})],
                         [50])

    def test_credits_in_focus_export_so_it_sums_to_billed(self):
        path = write_csv(self.path("c.csv"), CUR_TYPED, [
            ["2026-11-01", "U", SSO, "1", "100", "AmazonBedrock", "Usage"],
            ["2026-11-01", "U", "", "0", "-40", "AmazonBedrock", "Credit"]])
        s, _, out = run_pipeline(cur=path, out=self.tmp)
        with open(out["focus_export.csv"], newline="") as fh:
            rows = list(csv.DictReader(fh))
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[1]["x_LineItemType"], "Credit")

    def test_untyped_negative_rows_are_adjustments_and_warned(self):
        path = write_csv(self.path("c.csv"), CUR_HEADER,
                         [["2026-11-01", "U", SSO, "1", "100"], ["2026-11-01", "U", "", "0", "-40"]])
        s, _, _ = run_pipeline(cur=path, identity_map=IDENTITY_SAMPLE, out=self.tmp)
        self.assertEqual((s["usage_usd"], s["adjustments_usd"], s["billed_total_usd"]),
                         (100.0, -40.0, 60.0))
        self.assertEqual((s["attributed_pct"], s["unattributed_pct"]), (100.0, 0.0))
        self.assertTrue(any("line_item_line_item_type" in w for w in s["warnings"]))

    def test_percentages_stay_within_0_and_100(self):
        path = write_csv(self.path("c.csv"), CUR_HEADER, [
            ["2026-11-01", "U", SSO, "1", "100"], ["2026-11-01", "U", "", "0", "-400"],
            ["2026-11-01", "U", "arn:aws:iam::111122223333:user/nobody", "0", "-5"]])
        s, _, _ = run_pipeline(cur=path, identity_map=IDENTITY_SAMPLE, out=self.tmp)
        for key in ("attributed_pct", "unattributed_pct"):
            self.assertGreaterEqual(s[key], 0.0)
            self.assertLessEqual(s[key], 100.0)


class DataGapTest(unittest.TestCase):
    def test_missing_month_does_not_create_anomalies(self):
        recs = [record("2026-10-%02d" % d, 30) for d in range(1, 32)]
        recs += [record("2026-12-%02d" % d, 30) for d in range(1, 32)]
        self.assertEqual(evaluate_anomalies(recs), [])
        self.assertEqual(data_gaps(recs), [{"start": "2026-11-01", "end": "2026-11-30", "days": 30}])

    def test_evaluation_resumes_seven_days_after_gap(self):
        recs = [record("2026-10-%02d" % d, 30) for d in range(1, 11)]
        recs += [record("2026-10-%02d" % d, 30) for d in range(15, 22)]
        recs += [record("2026-10-22", 100)]
        self.assertEqual([a["date"] for a in evaluate_anomalies(recs)], ["2026-10-22"])


class StrictParsingTest(TmpCase):
    def _cur(self, cost="1.0", day="2026-11-01"):
        return write_csv(self.path("c.csv"), CUR_HEADER, [[day, "U", SSO, "1", cost]])

    def test_non_finite_and_blank_costs_rejected(self):
        for cost in ("NaN", "nan", "inf", "-Infinity", ""):
            with self.assertRaises(InputError, msg=cost):
                read_cur_csv(self._cur(cost=cost))

    def test_dates_with_junk_rejected_but_times_allowed(self):
        with self.assertRaises(InputError):
            read_cur_csv(self._cur(day="2026-11-03garbage"))
        for ok in ("2026-11-03", "2026-11-03 00:00:00.000", "2026-11-03T00:00:00Z",
                   "2026-11-03T00:00:00+00:00"):
            self.assertEqual(read_cur_csv(self._cur(day=ok))[0][0]["date"], "2026-11-03")

    def test_blank_usage_amount_and_tokens_default_to_zero(self):
        path = write_csv(self.path("c.csv"), CUR_HEADER, [["2026-11-01", "U", SSO, "", "1"]])
        self.assertEqual(read_cur_csv(path)[0][0]["usage_amount"], 0.0)

    def test_summary_json_is_strict_json(self):
        s, _, out = run_pipeline(cur=CUR_SAMPLE, claude_code=CC_SAMPLE, out=self.tmp)
        with open(out["summary.json"]) as fh:
            json.loads(fh.read(), parse_constant=lambda c: self.fail("non-finite " + c))


class EncodingAndCsvErrorsTest(TmpCase):
    def test_non_utf8_identity_map_exits_2(self):
        path = self.path("m.csv")
        with open(path, "wb") as fh:
            fh.write("principal_id,team,project\nJosé@example.com,t,p\n".encode("cp1252"))
        with self.assertRaises(InputError):
            load_identity_map(path)
        code, _, err = _quiet(main, ["report", "--cur", CUR_SAMPLE, "--identity-map", path,
                                     "--out", self.tmp])
        self.assertEqual(code, 2)
        self.assertIn("UTF-8", err)

    def test_nul_byte_exits_2(self):
        path = self.path("c.csv")
        with open(path, "w") as fh:
            fh.write(",".join(CUR_HEADER) + "\n2026-11-01,U\x00,p,1,1\n")
        code, _, err = _quiet(main, ["report", "--cur", path, "--out", self.tmp])
        self.assertEqual(code, 2)
        self.assertIn("malformed CSV", err)

    def test_row_with_extra_fields_rejected(self):
        path = self.path("c.csv")
        with open(path, "w") as fh:
            fh.write(",".join(CUR_HEADER) + "\n2026-11-01,U,p,1,1,unexpected\n")
        with self.assertRaises(InputError):
            read_cur_csv(path)

    def test_non_utf8_claude_code_file(self):
        path = self.path("cc.csv")
        with open(path, "wb") as fh:
            fh.write(b"date,user_id,model,input_tokens,output_tokens,cost_usd\n2026-11-01,\xe9,m,1,1,1\n")
        with self.assertRaises(InputError):
            read_claude_code_csv(path)

    def test_budgets_json_with_bom(self):
        path = self.path("b.json")
        with open(path, "w", encoding="utf-8-sig") as fh:
            fh.write('{"platform": 100}')
        self.assertEqual(load_budgets(path), {"platform": 100.0})

    def test_empty_file(self):
        path = self.path("empty.csv")
        open(path, "w").close()
        with self.assertRaises(InputError):
            read_cur_csv(path)


class FloatThresholdTest(unittest.TestCase):
    def test_exact_100_percent_fires(self):
        recs = [record("2026-11-%02d" % d, 0.1) for d in range(1, 11)]
        alerts = evaluate_budgets(recs, {"platform": 1})
        self.assertEqual([a["threshold_pct"] for a in alerts], [50, 80, 100])
        self.assertEqual([a["alert_date"] for a in alerts], ["2026-11-05", "2026-11-08", "2026-11-10"])


class ForecastTest(unittest.TestCase):
    def test_projection_warns_before_breach(self):
        recs = [record("2026-11-%02d" % d, 50) for d in range(1, 11)]  # $500 in 10 of 30 days
        alerts = evaluate_forecast(recs, {"platform": 1000})
        self.assertEqual(len(alerts), 1)
        self.assertEqual((alerts[0]["projected_month_end_usd"], alerts[0]["alert_date"]),
                         (1500.0, "2026-11-10"))

    def test_no_forecast_when_already_over_or_on_track(self):
        recs = [record("2026-11-%02d" % d, 50) for d in range(1, 11)]
        self.assertEqual(evaluate_forecast(recs, {"platform": 400}), [])   # already >100%
        self.assertEqual(evaluate_forecast(recs, {"platform": 2000}), [])  # on track

    def test_no_projection_for_complete_month(self):
        recs = [record("2026-11-%02d" % d, 10) for d in range(1, 31)]
        self.assertIsNone(budget_status(recs, {"platform": 100})[0]["projected_month_end_usd"])
        self.assertEqual(evaluate_forecast(recs, {"platform": 100}), [])

    def test_projection_uses_days_covered_when_data_starts_mid_month(self):
        recs = [record("2026-11-%02d" % d, 10) for d in range(21, 26)]  # 5 days
        self.assertEqual(budget_status(recs, {"platform": 1000})[0]["projected_month_end_usd"], 300.0)


class WeeklyViewTest(unittest.TestCase):
    def test_weeks_start_monday_and_flag_partial(self):
        # 2026-11-02 is a Monday.
        recs = [record("2026-11-%02d" % d, 10, team="a" if d % 2 else "b", principal="dev%d" % d)
                for d in range(2, 12)]
        weeks = summarize(recs)["by_week"]
        self.assertEqual([w["week_start"] for w in weeks], ["2026-11-02", "2026-11-09"])
        self.assertEqual([w["partial_week"] for w in weeks], [False, True])
        self.assertEqual(weeks[0]["total_usd"], 70.0)
        self.assertEqual(weeks[0]["by_team"], {"b": 40.0, "a": 30.0})
        self.assertEqual(len(weeks[0]["by_developer"]), 7)


class ExamplesTest(TmpCase):
    def test_example_files_load(self):
        here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        ex = os.path.join(here, "examples")
        mapping = load_identity_map(os.path.join(ex, "identity_map.csv"))
        self.assertIn("arn:aws:iam::111122223333:role/docpipelinebatchrole", mapping)
        self.assertEqual(load_budgets(os.path.join(ex, "budgets.json"))["platform"], 2500.0)
        s, _, _ = run_pipeline(claude_code=os.path.join(ex, "claude_code_usage.csv"),
                               identity_map=os.path.join(ex, "identity_map.csv"), out=self.tmp)
        self.assertEqual(s["claude_code"]["by_team"], {"platform": 5.31, "product": 0.74})


class SmallFixesTest(TmpCase):
    def test_claude_code_only_bedrock_mode_warns(self):
        s, _, _ = run_pipeline(claude_code=CC_SAMPLE, out=self.tmp)
        self.assertEqual(s["billed_total_usd"], 0.0)
        self.assertTrue(s["warnings"])
        self.assertNotIn("already included in the CUR totals", s["claude_code"]["note"])

    def test_report_records_kpi_separates_claude_code(self):
        _, _, out = run_pipeline(cur=CUR_SAMPLE, claude_code=CC_SAMPLE, out=self.tmp)
        with open(out["report.html"]) as fh:
            self.assertIn("5 (+2 Claude Code, not billed)", fh.read())

    def test_skipped_product_codes_reported_and_extendable(self):
        s, _, _ = run_pipeline(cur=CUR_SAMPLE, out=self.tmp)
        self.assertEqual(s["ingest"]["cur"]["skipped_product_codes"],
                         {"AmazonS3": {"rows": 1, "cost_usd": 9.99}})
        s2, _, _ = run_pipeline(cur=CUR_SAMPLE, out=self.tmp, extra_product_codes=["AmazonS3"])
        self.assertEqual(s2["billed_total_usd"], round(s["billed_total_usd"] + 9.99, 2))

    def test_focus_numbers_never_scientific(self):
        self.assertEqual(decimal_text(12345678901234.5), "12345678901234.5")
        self.assertEqual(decimal_text(1e16), "10000000000000000")
        self.assertEqual(decimal_text(1.25), "1.25")
        self.assertEqual(decimal_text(-0.0), "0")
        self.assertEqual(decimal_text(100.0), "100")


if __name__ == "__main__":
    unittest.main()


class DocsReviewFixesTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()

    def tearDown(self):
        self.tmp.cleanup()

    def _write(self, name, text):
        path = os.path.join(self.tmp.name, name)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(text)
        return path

    def test_identity_row_without_team_is_rejected(self):
        from cost_governance.identity import load_identity_map
        path = self._write("map.csv", "principal_id,team,project\nalice@example.com,,p\n")
        with self.assertRaises(InputError) as ctx:
            load_identity_map(path)
        self.assertIn("team is required", str(ctx.exception))

    def test_budget_key_case_mismatch_warns(self):
        from cost_governance.cli import run_pipeline
        cur = self._write("cur.csv",
            "line_item_usage_start_date,line_item_usage_type,line_item_iam_principal,"
            "line_item_usage_amount,line_item_unblended_cost\n"
            "2026-11-01,X,arn:aws:iam::111122223333:user/ci,1,5\n")
        imap = self._write("map.csv", "principal_id,team,project\nuser/ci,platform,p\n")
        budgets = self._write("b.json", '{"Platform": 100}')
        summary = run_pipeline(cur, None, imap, budgets, os.path.join(self.tmp.name, "out"))[0]
        self.assertTrue(any("case-sensitive" in w for w in summary["warnings"]))

    def test_focus_cell_neutralizes_bidi(self):
        from cost_governance.focus import safe_cell
        self.assertEqual(safe_cell("a\u202eb"), "a\ufffdb")


class SlackTracebackTest(unittest.TestCase):
    def test_printed_traceback_never_contains_url(self):
        import traceback
        from cost_governance.alerts import send_slack
        url = "https://hooks.slack.com/services/T000/B000/SECRETTOKEN"
        boom = OSError("connect failed for " + url)
        with mock.patch("urllib.request.urlopen", side_effect=boom):
            with self.assertRaises(RuntimeError) as ctx:
                send_slack([{"severity": "info", "message": "m"}], url, "x")
        text = "".join(traceback.format_exception(type(ctx.exception), ctx.exception,
                                                  ctx.exception.__traceback__))
        self.assertNotIn("SECRETTOKEN", text)
