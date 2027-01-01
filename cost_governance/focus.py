"""FOCUS-aligned CSV export (a subset of FinOps FOCUS columns).

Only billed (additive) records are exported, so Claude Code telemetry in
bedrock billing mode is never double-counted. Custom columns use the FOCUS
``x_`` prefix.

Column notes:
  BillingPeriodStart  first day of the record's billing period (the CUR
                      billing_period column if exported, else the usage month)
  BilledCost          CUR line_item_unblended_cost, whatever --cost-basis is
  BillingCurrency     CUR line_item_currency_code (USD if not exported)
  SubAccountId        CUR line_item_usage_account_id, if exported
  x_NetUnblendedCost  CUR line_item_net_unblended_cost, if exported
  ResourceId          the IAM principal / user ID (FOCUS has no principal
                      column; this is the attribution key)
  Tags                JSON object: team, project, developer, model (if known)
  UsageQuantity       CUR line_item_usage_amount, or Claude Code tokens
  UsageUnit           "Tokens" for Claude Code; empty for CUR rows because
                      the unit is not among the exported columns
  x_UsageType         CUR line_item_usage_type, verbatim
  x_LineItemType      CUR line_item_line_item_type, verbatim (empty if not
                      exported). Credits/refunds/taxes are exported so the
                      file sums to billed cost.

Numbers are written in plain decimal notation (never scientific).
"""
import csv
import json
from decimal import Decimal

from .report import neutralize

FOCUS_COLUMNS = [
    "BillingPeriodStart", "ProviderName", "ServiceName", "ResourceId", "Tags",
    "BilledCost", "BillingCurrency", "UsageQuantity", "UsageUnit", "x_UsageType",
    "x_LineItemType", "SubAccountId", "x_NetUnblendedCost",
]

PROVIDER_NAMES = {"aws": "AWS", "anthropic": "Anthropic"}

_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")


def safe_cell(value):
    """Neutralize formula injection and display-spoofing characters in free-text cells."""
    text = neutralize(str(value))
    return "'" + text if text.startswith(_FORMULA_PREFIXES) else text


def decimal_text(value):
    """Shortest exact decimal text for a float, without scientific notation."""
    text = format(Decimal(repr(float(value))), "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return "0" if text in ("-0", "") else text


def focus_rows(records):
    for r in records:
        if not r["cost_additive"]:
            continue
        tags = {"team": r["team"], "project": r["project"], "developer": r["developer"]}
        if r.get("model"):
            tags["model"] = r["model"]
        yield {
            "BillingPeriodStart": (r.get("billing_period") or r["date"][:7]) + "-01T00:00:00Z",
            "ProviderName": PROVIDER_NAMES.get(r["provider"], r["provider"]),
            "ServiceName": r["service"],
            "ResourceId": safe_cell(r["principal_id"]),
            "Tags": json.dumps(tags, sort_keys=True),
            "BilledCost": decimal_text(r["unblended_cost"] if r.get("unblended_cost") is not None
                                       else r["cost_usd"]),
            "BillingCurrency": r.get("currency") or "USD",
            "UsageQuantity": decimal_text(r["usage_amount"]),
            "UsageUnit": "Tokens" if r["source"] == "claude_code" else "",
            "x_UsageType": safe_cell(r["usage_type"]),
            "x_LineItemType": safe_cell(r.get("line_item_type", "")),
            "SubAccountId": safe_cell(r.get("account_id") or ""),
            "x_NetUnblendedCost": (decimal_text(r["net_cost"]) if r.get("net_cost") is not None
                                   else ""),
        }


def export_focus(records, path):
    count = 0
    with open(path, "w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=FOCUS_COLUMNS)
        writer.writeheader()
        for row in focus_rows(records):
            writer.writerow(row)
            count += 1
    return count
