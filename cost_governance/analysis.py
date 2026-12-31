"""Attribution summary over canonical records."""
import math
from collections import defaultdict
from datetime import date, timedelta

from .adapters import NEGATIVE_UNTYPED
from .identity import UNATTRIBUTED

NOT_IN_SOURCE = "(not in source)"
MONEY_DP = 6  # JSON keeps sub-cent spend visible; the HTML report formats for display


def _agg(rows, key, empty_label=UNATTRIBUTED):
    out = defaultdict(list)
    for r in rows:
        out[r.get(key) or empty_label].append(r["cost_usd"])
    totals = {k: round(math.fsum(v), MONEY_DP) for k, v in out.items()}
    return dict(sorted(totals.items(), key=lambda kv: (-kv[1], kv[0])))


def _pct(part, whole):
    return round(100.0 * part / whole, 1) + 0.0 if whole else 0.0  # + 0.0 drops "-0.0"


def week_start(iso_day):
    d = date.fromisoformat(iso_day)
    return (d - timedelta(days=d.weekday())).isoformat()  # Monday


def weekly(rows, period_start, period_end):
    """Spend per ISO week (Monday start) by team and by developer."""
    by_team = defaultdict(lambda: defaultdict(list))
    by_dev = defaultdict(lambda: defaultdict(list))
    for r in rows:
        w = week_start(r["date"])
        by_team[w][r["team"]].append(r["cost_usd"])
        by_dev[w][r["developer"]].append(r["cost_usd"])
    weeks = []
    for w in sorted(by_team):
        start = date.fromisoformat(w)
        end = start + timedelta(days=6)
        partial = (period_start is None or start < date.fromisoformat(period_start)
                   or end > date.fromisoformat(period_end))
        teams = {k: round(math.fsum(v), MONEY_DP) for k, v in by_team[w].items()}
        devs = {k: round(math.fsum(v), MONEY_DP) for k, v in by_dev[w].items()}
        weeks.append({
            "week_start": w,
            "partial_week": partial,
            "total_usd": round(math.fsum(c for v in by_team[w].values() for c in v), MONEY_DP),
            "by_team": dict(sorted(teams.items(), key=lambda kv: (-kv[1], kv[0]))),
            "by_developer": dict(sorted(devs.items(), key=lambda kv: (-kv[1], kv[0]))),
        })
    return weeks


def summarize(records, claude_code_billing="bedrock", data_label="user-supplied exports"):
    """Build the attribution summary.

    * usage: billed (additive) usage rows. Attribution percentages and all
      team/developer/project breakdowns are computed over usage only.
    * adjustments: billed CUR rows that are not usage (credits, refunds,
      taxes, ...), reported separately so a credit with no principal cannot
      push unattributed spend negative.
    * billed_total_usd = usage + adjustments (net).

    In bedrock mode Claude Code telemetry is reported in its own section and
    never added to billed totals, because the same spend is already in the
    CUR under the developer's IAM principal.
    """
    billed = [r for r in records if r["cost_additive"]]
    usage = [r for r in billed if r.get("is_usage", True)]
    adjustments = [r for r in billed if not r.get("is_usage", True)]
    cc = [r for r in records if r["source"] == "claude_code"]
    cur = [r for r in records if r["source"] == "cur"]

    usage_total = math.fsum(r["cost_usd"] for r in usage)
    adjustments_total = math.fsum(r["cost_usd"] for r in adjustments)
    unattributed = math.fsum(r["cost_usd"] for r in usage if r["team"] == UNATTRIBUTED)
    attributed = usage_total - unattributed

    by_method = defaultdict(lambda: {"records": 0, "costs": []})
    for r in usage:
        by_method[r["mapped_by"]]["records"] += 1
        by_method[r["mapped_by"]]["costs"].append(r["cost_usd"])

    dates = sorted(r["date"] for r in records)
    period_start, period_end = (dates[0], dates[-1]) if dates else (None, None)

    warnings = []
    if cc and not cur and claude_code_billing == "bedrock":
        warnings.append("Only a Claude Code file was supplied in bedrock billing mode: its cost "
                        "is not counted as billed spend, and budgets and anomalies were not "
                        "evaluated. Add --cur, or use --claude-code-billing anthropic if "
                        "Claude Code is billed outside AWS.")
    if any(r.get("line_item_type") == NEGATIVE_UNTYPED for r in cur):
        warnings.append("Negative-cost CUR rows were found but line_item_line_item_type was not "
                        "exported; they were treated as credits/adjustments. Positive taxes or "
                        "fees cannot be separated from usage without that column. Re-export "
                        "with line_item_line_item_type (see examples/athena_bedrock_export.sql).")

    if claude_code_billing == "bedrock":
        if cur:
            note = ("Claude Code is billed through Amazon Bedrock: this spend is already "
                    "included in the CUR totals above. Shown for developer/model/session "
                    "breakdown only; NOT added to totals, budgets, anomalies or FOCUS export.")
        else:
            note = ("Claude Code is billed through Amazon Bedrock, but no CUR file was supplied, "
                    "so this spend is not reflected in billed totals. Shown for breakdown only.")
    else:
        note = ("User declared Claude Code billed outside AWS (seats/API keys) and disjoint "
                "from the CUR; its cost IS included in the totals above.")

    cc_section = {
        "billing_mode": claude_code_billing,
        "additive": claude_code_billing == "anthropic",
        "note": note,
        "reported_cost_usd": round(math.fsum(r["cost_usd"] for r in cc), MONEY_DP),
        "record_count": len(cc),
        "input_tokens": sum(r["input_tokens"] or 0 for r in cc),
        "output_tokens": sum(r["output_tokens"] or 0 for r in cc),
        "sessions": len({r["session_id"] for r in cc if r["session_id"]}),
        "by_developer": _agg(cc, "developer"),
        "by_team": _agg(cc, "team"),
        "by_model": _agg(cc, "model", NOT_IN_SOURCE),
    }

    return {
        "data_label": data_label,
        "period": {"start": period_start, "end": period_end},
        "currency": "USD",
        "billed_total_usd": round(usage_total + adjustments_total, MONEY_DP),
        "usage_usd": round(usage_total, MONEY_DP),
        "adjustments_usd": round(adjustments_total, MONEY_DP),
        "adjustments_by_type": _agg(adjustments, "line_item_type", "(unknown)"),
        "attributed_usd": round(attributed, MONEY_DP),
        "unattributed_usd": round(unattributed, MONEY_DP),
        "attributed_pct": _pct(attributed, usage_total),
        "unattributed_pct": _pct(unattributed, usage_total),
        "record_count": len(records),
        "billed_record_count": len(billed),
        "claude_code_record_count": len(cc),
        "by_team": _agg(usage, "team"),
        "by_developer": _agg(usage, "developer"),
        "by_principal": _agg(usage, "principal_id", "(no principal)"),
        "by_project": _agg(usage, "project"),
        "by_service": _agg(usage, "service"),
        "by_model": _agg(usage, "model", NOT_IN_SOURCE),
        "by_usage_type": _agg([r for r in usage if r["source"] == "cur"],
                              "usage_type", NOT_IN_SOURCE),
        "by_week": weekly(usage, period_start, period_end),
        "attribution_by_match_method": {
            k: {"records": v["records"], "cost_usd": round(math.fsum(v["costs"]), MONEY_DP),
                "pct_of_usage": _pct(math.fsum(v["costs"]), usage_total)}
            for k, v in sorted(by_method.items())},
        "claude_code": cc_section,
        "warnings": warnings,
    }
