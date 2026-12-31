import csv
import json
import os
import tempfile
import unittest

from cost_governance.alerts import slack_payload, validate_slack_webhook, write_alert_log
from cost_governance.analysis import summarize
from cost_governance.focus import FOCUS_COLUMNS, export_focus, safe_cell
from cost_governance.report import render_html
from tests.helpers import record


class FocusExportTest(unittest.TestCase):
    def _export(self, records):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "focus.csv")
            n = export_focus(records, path)
            with open(path, newline="", encoding="utf-8") as fh:
                rows = list(csv.DictReader(fh))
                fh.seek(0)
                header = next(csv.reader(fh))
        return n, header, rows

    def test_columns_and_values(self):
        n, header, rows = self._export([record("2026-11-17", 1.25, principal="arn:aws:iam::111122223333:user/u")])
        self.assertEqual(header, FOCUS_COLUMNS)
        self.assertEqual(n, 1)
        row = rows[0]
        self.assertEqual(row["BillingPeriodStart"], "2026-11-01T00:00:00Z")
        self.assertEqual((row["ProviderName"], row["ServiceName"]), ("AWS", "Amazon Bedrock"))
        self.assertEqual(row["ResourceId"], "arn:aws:iam::111122223333:user/u")
        self.assertEqual(row["BilledCost"], "1.25")
        self.assertEqual(row["BillingCurrency"], "USD")
        self.assertEqual(row["UsageUnit"], "")
        self.assertEqual(row["x_UsageType"], "SYNTHETIC-USAGE-TYPE")
        self.assertEqual(json.loads(row["Tags"]),
                         {"team": "platform", "project": "proj",
                          "developer": "arn:aws:iam::111122223333:user/u"})

    def test_only_billed_records_exported(self):
        n, _, rows = self._export([record(cost=10),
                                   record(cost=7, additive=False, source="claude_code")])
        self.assertEqual(n, 1)
        self.assertEqual(sum(float(r["BilledCost"]) for r in rows), 10.0)

    def test_claude_code_anthropic_rows(self):
        rec = record(cost=3, source="claude_code", provider="anthropic", model="claude-sonnet",
                     usage_amount=1200.0)
        _, _, rows = self._export([rec])
        self.assertEqual((rows[0]["ProviderName"], rows[0]["ServiceName"], rows[0]["UsageUnit"]),
                         ("Anthropic", "Claude Code", "Tokens"))
        self.assertEqual(json.loads(rows[0]["Tags"])["model"], "claude-sonnet")

    def test_formula_injection_neutralized_but_credits_kept(self):
        _, _, rows = self._export([record(cost=-2.5, principal="=HYPERLINK(\"x\")")])
        self.assertEqual(rows[0]["ResourceId"], "'=HYPERLINK(\"x\")")
        self.assertEqual(rows[0]["BilledCost"], "-2.5")
        self.assertEqual(safe_cell("arn:aws:iam::1:user/u"), "arn:aws:iam::1:user/u")


class SummaryTest(unittest.TestCase):
    def test_unattributed_reported_honestly(self):
        s = summarize([record(cost=75), record(cost=25, team="(unattributed)", mapped_by="unmapped")])
        self.assertEqual((s["billed_total_usd"], s["attributed_pct"], s["unattributed_pct"]),
                         (100.0, 75.0, 25.0))
        self.assertEqual(s["unattributed_usd"], 25.0)
        self.assertEqual(s["attribution_by_match_method"]["unmapped"]["pct_of_usage"], 25.0)

    def test_bedrock_mode_claude_code_reported_not_added(self):
        cc = record(cost=40, additive=False, source="claude_code", model="claude-sonnet",
                    input_tokens=10, output_tokens=5, session_id="s1")
        s = summarize([record(cost=100), cc])
        self.assertEqual(s["billed_total_usd"], 100.0)
        self.assertEqual(s["claude_code"]["reported_cost_usd"], 40.0)
        self.assertFalse(s["claude_code"]["additive"])
        self.assertEqual(s["claude_code"]["by_model"], {"claude-sonnet": 40.0})
        self.assertEqual(s["claude_code"]["sessions"], 1)

    def test_empty_input(self):
        s = summarize([])
        self.assertEqual((s["billed_total_usd"], s["attributed_pct"]), (0.0, 0.0))


class HtmlReportTest(unittest.TestCase):
    XSS = "<script>alert(1)</script>"

    def _page(self, synthetic=False):
        recs = [record(cost=10, team=self.XSS, principal="arn:aws:iam::1:user/\"><img src=x>",
                       usage_type=self.XSS)]
        s = summarize(recs)
        alerts = [{"type": "budget", "severity": "critical", "team": self.XSS,
                   "crossed_on": "2026-11-01", "message": self.XSS}]
        s["warnings"] = [self.XSS]
        s["data_gaps"] = [{"start": self.XSS, "end": "x", "days": 1}]
        return render_html(s, alerts, [{"team": self.XSS, "month": "2026-11", "spend_usd": 10,
                                        "budget_usd": 5, "pct_of_budget": 200.0,
                                        "projected_month_end_usd": None,
                                        "projected_pct_of_budget": None}], synthetic)

    def test_all_untrusted_values_escaped(self):
        page = self._page()
        self.assertNotIn(self.XSS, page)
        self.assertNotIn("<img", page)
        self.assertIn("&lt;script&gt;", page)
        self.assertNotIn("<script", page.lower())

    def test_csp_and_no_external_resources(self):
        page = self._page()
        self.assertIn("default-src 'none'", page)
        self.assertNotIn("http://", page)
        self.assertNotIn("https://", page)

    def test_display_spoofing_characters_neutralized(self):
        from cost_governance.report import render_html
        s = summarize([record(cost=1, team="team\u202eevil", principal="dev\x07\u2066x")])
        page = render_html(s, [], [])
        for ch in ("\u202e", "\u2066", "\x07"):
            self.assertNotIn(ch, page)
        self.assertIn("team\ufffdevil", page)
        text = slack_payload([{"severity": "info", "message": "a\u202eb"}], "x")["text"]
        self.assertNotIn("\u202e", text)

    def test_synthetic_banner(self):
        self.assertIn("SYNTHETIC DEMO DATA", self._page(synthetic=True))
        self.assertNotIn("SYNTHETIC DEMO DATA", self._page(synthetic=False))


class AlertsOutputTest(unittest.TestCase):
    def test_alert_log_is_json_lines(self):
        alerts = [{"type": "anomaly", "severity": "warning", "team": "t", "message": "m"}] * 2
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "alerts.jsonl")
            write_alert_log(alerts, path, "SYNTHETIC DEMO DATA")
            with open(path) as fh:
                lines = [json.loads(line) for line in fh]
        self.assertEqual(len(lines), 2)
        self.assertEqual(lines[0]["data_label"], "SYNTHETIC DEMO DATA")

    def test_slack_webhook_validation(self):
        validate_slack_webhook("https://hooks.slack.com/services/T000/B000/XXXX")
        for bad in ("http://hooks.slack.com/services/x", "https://example.com/hook",
                    "https://hooks.slack.com.evil.example/x", "https://u:p@hooks.slack.com/x",
                    "https://hooks.slack.com:8443/x", "file:///etc/passwd", ""):
            with self.assertRaises(ValueError, msg=bad):
                validate_slack_webhook(bad)

    def test_slack_payload_is_summarized(self):
        alerts = [{"severity": "info", "message": "i%d" % i} for i in range(30)] + [
            {"severity": "critical", "message": "boom"}]
        text = slack_payload(alerts, "label")["text"]
        self.assertIn("31 alert(s)", text)
        self.assertIn("[critical] boom", text.splitlines()[1])
        self.assertIn("6 more", text)


if __name__ == "__main__":
    unittest.main()
