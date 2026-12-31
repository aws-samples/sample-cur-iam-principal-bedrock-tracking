"""Shared test helpers. All data used in tests is synthetic."""
import csv
import os

FIXTURES = os.path.join(os.path.dirname(__file__), "fixtures")
CUR_SAMPLE = os.path.join(FIXTURES, "synthetic_cur_sample.csv")
CC_SAMPLE = os.path.join(FIXTURES, "synthetic_claude_code_sample.csv")
IDENTITY_SAMPLE = os.path.join(FIXTURES, "synthetic_identity_map.csv")

CUR_HEADER = ["line_item_usage_start_date", "line_item_usage_type", "line_item_iam_principal",
              "line_item_usage_amount", "line_item_unblended_cost"]


def write_csv(path, header, rows):
    with open(path, "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(header)
        w.writerows(rows)
    return path


def record(date="2026-11-01", cost=1.0, team="platform", additive=True, source="cur",
           principal="p", **extra):
    """A canonical, already identity-mapped record."""
    rec = {
        "date": date, "provider": "aws",
        "service": "Amazon Bedrock" if source == "cur" else "Claude Code",
        "source": source, "usage_type": "SYNTHETIC-USAGE-TYPE" if source == "cur" else "",
        "line_item_type": "", "is_usage": True,
        "principal_id": principal, "usage_amount": 1.0, "cost_usd": cost, "model": "",
        "input_tokens": None, "output_tokens": None, "session_id": "",
        "cost_additive": additive, "team": team, "project": "proj", "developer": principal,
        "mapped_by": "exact",
    }
    rec.update(extra)
    return rec
