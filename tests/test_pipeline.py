"""End-to-end tests: synthetic demo and report command."""
import contextlib
import io
import json
import os
import tempfile
import unittest
from unittest import mock

from cost_governance import cli, demo
from cost_governance.cli import main, run_pipeline
from tests.helpers import CC_SAMPLE, CUR_SAMPLE, IDENTITY_SAMPLE


def _quiet(fn, *args, **kwargs):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = fn(*args, **kwargs)
    return code, out.getvalue(), err.getvalue()


class DemoPipelineTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.out = os.path.join(cls.tmp.name, "demo")
        # Fixed "report generated" time so two demo runs are byte-identical.
        cls.env = mock.patch.dict(os.environ, {"SOURCE_DATE_EPOCH": "1798761600"})
        cls.env.start()
        # The demo must never touch the network.
        with mock.patch("urllib.request.urlopen", side_effect=AssertionError("network call")):
            cls.code, cls.stdout, _ = _quiet(main, ["demo", "--out", cls.out])
        with open(os.path.join(cls.out, "summary.json")) as fh:
            cls.result = json.load(fh)
        cls.summary = cls.result["summary"]
        cls.alerts = cls.result["alerts"]

    @classmethod
    def tearDownClass(cls):
        cls.env.stop()
        cls.tmp.cleanup()

    def test_one_command_succeeds_and_writes_outputs(self):
        self.assertEqual(self.code, 0)
        for name in ("summary.json", "alerts.jsonl", "report.html", "focus_export.csv",
                     "demo-data/README.txt"):
            self.assertTrue(os.path.exists(os.path.join(self.out, name)), name)

    def test_labelled_synthetic_everywhere(self):
        self.assertEqual(self.summary["data_label"], "SYNTHETIC DEMO DATA")
        self.assertIn("SYNTHETIC DEMO DATA", self.stdout)
        with open(os.path.join(self.out, "report.html")) as fh:
            self.assertIn("SYNTHETIC DEMO DATA", fh.read())
        with open(os.path.join(self.out, "alerts.jsonl")) as fh:
            self.assertTrue(all(json.loads(l)["data_label"] == "SYNTHETIC DEMO DATA" for l in fh))
        with open(os.path.join(self.out, "demo-data", "README.txt")) as fh:
            self.assertIn("SYNTHETIC", fh.read())

    def test_shape_3_teams_25_principals_60_days(self):
        teams = set(self.summary["by_team"]) - {"(unattributed)"}
        self.assertEqual(teams, {"platform", "product", "data"})
        self.assertEqual(len(self.summary["by_principal"]), 25)
        self.assertEqual(self.summary["period"], {"start": "2026-10-01", "end": "2026-11-29"})

    def test_seeded_budget_breach(self):
        critical = [a for a in self.alerts if a["severity"] == "critical"]
        self.assertEqual([(a["team"], a["month"]) for a in critical], [("platform", "2026-11")])

    def test_seeded_anomaly(self):
        anomalies = [(a["team"], a["date"]) for a in self.alerts if a["type"] == "anomaly"]
        self.assertEqual(anomalies, [("platform", "2026-11-08"), ("platform", "2026-11-09"),
                                     ("platform", "2026-11-10")])

    def test_unattributed_is_the_unmapped_shared_role(self):
        s = self.summary
        self.assertGreater(s["unattributed_usd"], 0)
        self.assertLess(s["unattributed_pct"], 5)
        self.assertAlmostEqual(s["attributed_pct"] + s["unattributed_pct"], 100.0, places=1)
        self.assertEqual(s["by_principal"][demo.SHARED_ROLE], s["unattributed_usd"])

    def test_all_identity_paths_exercised(self):
        self.assertEqual(set(self.summary["attribution_by_match_method"]),
                         {"session", "user", "role", "unmapped"})

    def test_claude_code_not_added_in_demo(self):
        cc = self.summary["claude_code"]
        self.assertEqual(cc["billing_mode"], "bedrock")
        self.assertGreater(cc["reported_cost_usd"], 0)
        self.assertEqual(self.summary["by_service"], {"Amazon Bedrock": self.summary["usage_usd"]})

    def test_non_bedrock_rows_skipped(self):
        self.assertEqual(self.summary["ingest"]["cur"]["rows_skipped_not_bedrock"], 2)

    def test_deterministic(self):
        with tempfile.TemporaryDirectory() as tmp:
            out2 = os.path.join(tmp, "again")
            _quiet(main, ["demo", "--out", out2])
            for name in ("summary.json", "alerts.jsonl", "focus_export.csv", "report.html"):
                with open(os.path.join(self.out, name)) as a, open(os.path.join(out2, name)) as b:
                    self.assertEqual(a.read(), b.read(), name)


class NoDoubleCountingTest(unittest.TestCase):
    def _run(self, **kwargs):
        with tempfile.TemporaryDirectory() as tmp:
            summary, _, _ = run_pipeline(cur=CUR_SAMPLE, identity_map=IDENTITY_SAMPLE,
                                         out=tmp, **kwargs)
        return summary

    def test_bedrock_mode_does_not_change_cur_total(self):
        cur_only = self._run()
        with_cc = self._run(claude_code=CC_SAMPLE, claude_code_billing="bedrock")
        self.assertEqual(cur_only["billed_total_usd"], 12.0)
        self.assertEqual(with_cc["billed_total_usd"], cur_only["billed_total_usd"])
        self.assertEqual(with_cc["by_team"], cur_only["by_team"])
        self.assertEqual(with_cc["claude_code"]["reported_cost_usd"], 6.0)

    def test_anthropic_mode_adds_declared_disjoint_cost(self):
        s = self._run(claude_code=CC_SAMPLE, claude_code_billing="anthropic")
        self.assertEqual(s["billed_total_usd"], 18.0)
        self.assertTrue(s["claude_code"]["additive"])
        self.assertIn("disjoint", s["claude_code"]["note"])

    def test_fixture_attribution(self):
        s = self._run()
        self.assertEqual((s["unattributed_usd"], s["attributed_pct"], s["unattributed_pct"]),
                         (2.5, 79.2, 20.8))


class ReportCommandTest(unittest.TestCase):
    def test_report_command(self):
        with tempfile.TemporaryDirectory() as tmp:
            code, out, _ = _quiet(main, ["report", "--cur", CUR_SAMPLE, "--claude-code", CC_SAMPLE,
                                         "--identity-map", IDENTITY_SAMPLE, "--out", tmp])
            self.assertEqual(code, 0)
            self.assertIn("NOT added to totals", out)
            self.assertTrue(os.path.exists(os.path.join(tmp, "report.html")))

    def test_bad_input_exits_2(self):
        with tempfile.TemporaryDirectory() as tmp:
            bad = os.path.join(tmp, "bad.csv")
            with open(bad, "w") as fh:
                fh.write("a,b\n1,2\n")
            code, _, err = _quiet(main, ["report", "--cur", bad, "--out", tmp])
        self.assertEqual(code, 2)
        self.assertIn("missing required column", err)

    def test_invalid_webhook_rejected_before_any_work(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(SystemExit):
                _quiet(main, ["report", "--cur", CUR_SAMPLE, "--out", os.path.join(tmp, "o"),
                              "--slack-webhook", "https://example.com/x"])
            self.assertFalse(os.path.exists(os.path.join(tmp, "o")))

    def test_slack_only_called_when_explicitly_passed(self):
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(cli, "send_slack") as sender:
                _quiet(main, ["report", "--cur", CUR_SAMPLE, "--identity-map", IDENTITY_SAMPLE,
                              "--out", tmp])
                sender.assert_not_called()
                budgets = os.path.join(tmp, "b.json")
                with open(budgets, "w") as fh:
                    fh.write('{"platform": 10}')
                url = "https://hooks.slack.com/services/T000/B000/XXXX"
                code, _, _ = _quiet(main, ["report", "--cur", CUR_SAMPLE, "--identity-map",
                                           IDENTITY_SAMPLE, "--budgets", budgets, "--out", tmp,
                                           "--slack-webhook", url])
                self.assertEqual(code, 0)
                sender.assert_called_once()

    def test_slack_failure_exits_3_and_hides_url(self):
        with tempfile.TemporaryDirectory() as tmp:
            budgets = os.path.join(tmp, "b.json")
            with open(budgets, "w") as fh:
                fh.write('{"platform": 10}')
            url = "https://hooks.slack.com/services/T000/B000/SECRETTOKEN"
            with mock.patch("urllib.request.urlopen", side_effect=OSError("boom")):
                code, out, err = _quiet(main, ["report", "--cur", CUR_SAMPLE, "--identity-map",
                                               IDENTITY_SAMPLE, "--budgets", budgets, "--out", tmp,
                                               "--slack-webhook", url])
            self.assertTrue(os.path.exists(os.path.join(tmp, "alerts.jsonl")))
        self.assertEqual(code, 3)
        self.assertNotIn("SECRETTOKEN", out + err)


if __name__ == "__main__":
    unittest.main()
