import os
import tempfile
import unittest

from cost_governance.adapters import InputError, read_claude_code_csv, read_cur_csv
from tests.helpers import CC_SAMPLE, CUR_HEADER, CUR_SAMPLE, write_csv


class CurAdapterTest(unittest.TestCase):
    def test_reads_documented_cur_columns(self):
        records, stats = read_cur_csv(CUR_SAMPLE)
        self.assertEqual({k: stats[k] for k in ("rows_read", "rows_skipped_not_bedrock",
                                                "skipped_product_codes")},
                         {"rows_read": 6, "rows_skipped_not_bedrock": 1,
                          "skipped_product_codes": {"AmazonS3": {"rows": 1, "cost_usd": 9.99}}})
        self.assertEqual(stats["cost_basis"], "unblended")
        self.assertEqual(len(records), 5)
        first = records[0]
        self.assertEqual(first["date"], "2026-11-01")  # Athena timestamp truncated to date
        self.assertEqual(first["service"], "Amazon Bedrock")
        self.assertEqual(first["usage_amount"], 120000.0)
        self.assertAlmostEqual(first["cost_usd"], 3.60)
        self.assertTrue(first["cost_additive"])
        self.assertAlmostEqual(sum(r["cost_usd"] for r in records), 12.00)

    def test_usage_type_is_verbatim_and_never_parsed(self):
        records, _ = read_cur_csv(CUR_SAMPLE)
        self.assertEqual(records[0]["usage_type"], "SYNTHETIC-USAGE-TYPE-INPUT")
        for r in records:
            self.assertEqual(r["model"], "")
            self.assertIsNone(r["input_tokens"])
            self.assertIsNone(r["output_tokens"])

    def test_both_bedrock_product_codes_kept(self):
        records, _ = read_cur_csv(CUR_SAMPLE)
        principals = {r["principal_id"] for r in records}
        self.assertIn("arn:aws:iam::111122223333:user/ci-bot", principals)  # AmazonBedrockService

    def test_product_code_column_is_optional(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = write_csv(os.path.join(tmp, "c.csv"), CUR_HEADER,
                             [["2026-11-01", "SYNTHETIC", "arn:aws:iam::111122223333:user/u", "1", "2.5"]])
            records, stats = read_cur_csv(path)
        self.assertEqual(len(records), 1)
        self.assertEqual(stats["rows_skipped_not_bedrock"], 0)

    def test_utf8_bom_header(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "bom.csv")
            with open(path, "w", encoding="utf-8-sig", newline="") as fh:
                fh.write(",".join(CUR_HEADER) + "\n2026-11-01,X,p,1,1.0\n")
            records, _ = read_cur_csv(path)
        self.assertEqual(len(records), 1)

    def test_missing_column_is_a_clear_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = write_csv(os.path.join(tmp, "c.csv"), CUR_HEADER[:-1], [["2026-11-01", "X", "p", "1"]])
            with self.assertRaises(InputError) as ctx:
                read_cur_csv(path)
        self.assertIn("line_item_unblended_cost", str(ctx.exception))

    def test_bad_number_reports_line(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = write_csv(os.path.join(tmp, "c.csv"), CUR_HEADER,
                             [["2026-11-01", "X", "p", "1", "1.0"],
                              ["2026-11-02", "X", "p", "1", "abc"]])
            with self.assertRaises(InputError) as ctx:
                read_cur_csv(path)
        self.assertIn(":3:", str(ctx.exception))

    def test_bad_date_is_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = write_csv(os.path.join(tmp, "c.csv"), CUR_HEADER, [["11/01/2026", "X", "p", "1", "1"]])
            with self.assertRaises(InputError):
                read_cur_csv(path)

    def test_negative_credit_preserved(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = write_csv(os.path.join(tmp, "c.csv"), CUR_HEADER, [["2026-11-01", "X", "p", "0", "-4.25"]])
            records, _ = read_cur_csv(path)
        self.assertEqual(records[0]["cost_usd"], -4.25)


class RealExportShapeTest(unittest.TestCase):
    """Shapes observed in a real (redacted) Amazon Athena export; values here are synthetic."""

    def test_athena_scientific_notation_and_fractional_amounts(self):
        header = CUR_HEADER + ["line_item_product_code", "line_item_line_item_type"]
        principal = "arn:aws:sts::111122223333:assumed-role/RoleA/dev01@example.com"
        with tempfile.TemporaryDirectory() as tmp:
            path = write_csv(os.path.join(tmp, "c.csv"), header, [
                ["2026-08-05", "SYNTHETIC-MODEL-input-tokens", principal, "0.003", "1.5E-5",
                 "AmazonBedrockService", "Usage"],
                ["2026-08-05", "SYNTHETIC-MODEL-output-tokens", principal, "65.199", "0.40749375",
                 "AmazonBedrockService", "Usage"],
                ["2026-10-15", "SYNTHETIC-OTHER-input-tokens", principal, "0.049", "0.0",
                 "AmazonBedrock", "Usage"]])
            records, stats = read_cur_csv(path)
        self.assertEqual(stats["rows_skipped_not_bedrock"], 0)
        self.assertEqual(records[0]["cost_usd"], 1.5e-05)
        self.assertEqual(records[1]["usage_amount"], 65.199)
        self.assertTrue(all(r["is_usage"] for r in records))
        self.assertEqual(records[0]["usage_type"], "SYNTHETIC-MODEL-input-tokens")


class RecordTest(unittest.TestCase):
    def test_dict_style_access(self):
        from cost_governance.adapters import Record
        r = Record(date="2026-11-01", cost_usd=1.5)
        self.assertEqual((r["date"], r["cost_usd"], r.get("model", "x")), ("2026-11-01", 1.5, "x"))
        r["team"] = "platform"
        r.update({"project": "p"})
        self.assertEqual((r["team"], r["project"]), ("platform", "p"))
        with self.assertRaises(KeyError):
            r["nope"]
        with self.assertRaises(TypeError):
            Record(nope=1)


class SubCentSpendTest(unittest.TestCase):
    def test_sub_cent_spend_stays_visible(self):
        from cost_governance.analysis import summarize
        from cost_governance.report import _money
        from tests.helpers import record
        s = summarize([record(cost=0.0004125), record(cost=0.0018425)])
        self.assertEqual(s["usage_usd"], 0.002255)
        self.assertEqual(s["by_team"], {"platform": 0.002255})
        self.assertEqual(_money(0.002255), "<$0.01")
        self.assertEqual(_money(0.006), "$0.01")
        self.assertEqual(_money(0.0), "$0.00")


class ClaudeCodeAdapterTest(unittest.TestCase):
    def test_reads_import_format(self):
        records, stats = read_claude_code_csv(CC_SAMPLE)
        self.assertEqual(stats["rows_read"], 2)
        alice = records[0]
        self.assertEqual(alice["service"], "Claude Code")
        self.assertEqual(alice["principal_id"], "alice@example.com")
        self.assertEqual(alice["model"], "claude-sonnet")
        self.assertEqual((alice["input_tokens"], alice["output_tokens"]), (150000, 30000))
        self.assertEqual(alice["usage_amount"], 180000.0)
        self.assertEqual(alice["session_id"], "s-1")

    def test_bedrock_billing_is_non_additive_by_default(self):
        records, _ = read_claude_code_csv(CC_SAMPLE)
        self.assertTrue(all(not r["cost_additive"] for r in records))
        self.assertTrue(all(r["provider"] == "aws" for r in records))

    def test_anthropic_billing_is_additive(self):
        records, _ = read_claude_code_csv(CC_SAMPLE, billing="anthropic")
        self.assertTrue(all(r["cost_additive"] for r in records))
        self.assertTrue(all(r["provider"] == "anthropic" for r in records))

    def test_unknown_billing_mode_rejected(self):
        with self.assertRaises(InputError):
            read_claude_code_csv(CC_SAMPLE, billing="both")

    def test_session_id_optional(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = write_csv(os.path.join(tmp, "cc.csv"),
                             ["date", "user_id", "model", "input_tokens", "output_tokens", "cost_usd"],
                             [["2026-11-01", "u@example.com", "m", "10", "5", "0.1"]])
            records, _ = read_claude_code_csv(path)
        self.assertEqual(records[0]["session_id"], "")

    def test_missing_required_column(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = write_csv(os.path.join(tmp, "cc.csv"), ["date", "user_id", "cost_usd"],
                             [["2026-11-01", "u", "1"]])
            with self.assertRaises(InputError) as ctx:
                read_claude_code_csv(path)
        self.assertIn("input_tokens", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
