"""Attribution summary over canonical records."""
import math
from collections import defaultdict
from datetime import date, timedelta

from .adapters import InputError, NEGATIVE_UNTYPED
from .identity import NO_PRINCIPAL, UNATTRIBUTED, parse_principal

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


def resolve_currency(records):
    """(currency, source). Mixed currencies are refused rather than summed.

    source is "export" when line_item_currency_code was exported, otherwise
    "assumed" (USD, with a warning in the summary).
    """
    cur_codes = {r["currency"] for r in records if r["source"] == "cur" and r.get("currency")}
    cur_untyped = any(r["source"] == "cur" and not r.get("currency") for r in records)
    if len(cur_codes) > 1:
        raise InputError("the CUR export contains more than one currency (%s); amounts in "
                         "different currencies cannot be added. Export one currency per run."
                         % ", ".join(sorted(cur_codes)))
    if cur_codes and cur_untyped:
        raise InputError("some CUR rows have line_item_currency_code and some do not")
    currency = next(iter(cur_codes)) if cur_codes else "USD"
    additive_cc = any(r["source"] == "claude_code" and r["cost_additive"] for r in records)
    if additive_cc and currency != "USD":
        raise InputError("the CUR export is in %s but the Claude Code file is in USD; with "
                         "--claude-code-billing anthropic both must use the same currency"
                         % currency)
    has_cur = any(r["source"] == "cur" for r in records)
    return currency, ("export" if cur_codes or not has_cur else "assumed")


def _basis_totals(rows, field):
    values = [(r.get("is_usage", True), r.get(field)) for r in rows]
    if any(v is None for _, v in values):
        return None
    usage = math.fsum(v for u, v in values if u)
    adjustments = math.fsum(v for u, v in values if not u)
    return {"usage": round(usage, MONEY_DP), "adjustments": round(adjustments, MONEY_DP),
            "total": round(usage + adjustments, MONEY_DP)}


def cost_basis_summary(records, basis):
    """Unblended and (if exported) after-discount totals for the CUR rows, side by side.

    The after-discount total is omitted (None) when any row has no value for it.
    """
    cur = [r for r in records if r["source"] == "cur" and r["cost_additive"]]
    unblended = _basis_totals(cur, "unblended_cost")
    net = _basis_totals(cur, "net_cost") if cur else None
    return {
        "basis": basis,
        "basis_column": ("line_item_net_unblended_cost" if basis == "net"
                         else "line_item_unblended_cost"),
        "unblended": unblended,
        "net_unblended": net,
        "net_minus_unblended": (round(net["total"] - unblended["total"], MONEY_DP)
                                if net and unblended else None),
    }


def freshness(records, generated_at):
    """Data-through date overall and per team (usage rows only)."""
    usage = [r for r in records if r["cost_additive"] and r.get("is_usage", True)]
    last = {}
    for r in usage:
        if r["date"] > last.get(r["team"], ""):
            last[r["team"]] = r["date"]
    through = max(last.values()) if last else None
    return {
        "generated_at": generated_at,
        "data_through": through,
        "team_data_through": dict(sorted(last.items())),
        # "(unattributed)" is not a team, so it is not flagged.
        "teams_behind": sorted(t for t, d in last.items() if d < through and t != UNATTRIBUTED),
    }


def suggested_mapping(principal_id):
    """(suggested identity-map key, action) for an unmapped principal."""
    if not principal_id:
        return "", ("Rows have no IAM principal (for example, charges not tied to a caller). "
                    "They cannot be mapped; review them in the CUR.")
    p = parse_principal(principal_id)
    if p["kind"] == "assumed-role":
        return ("arn:%s:iam::%s:role/%s" % (p["partition"], p["account"], p["role"]),
                "Map the role to a team (the developer is taken from the session name %r), "
                "or map the session name alone to one developer." % p["session"])
    if p["kind"] == "role":
        return ("arn:%s:iam::%s:role/%s" % (p["partition"], p["account"], p["role"]),
                "Map the role to the team that owns it.")
    if p["kind"] == "user":
        return ("arn:%s:iam::%s:user/%s" % (p["partition"], p["account"], p["user"]),
                "Map the IAM user to a team and, if it is a person, a developer.")
    return principal_id, "Map this principal string exactly."


def unattributed_principals(usage, limit=None):
    """Actionable list of unmapped principals, largest spend first."""
    groups = defaultdict(lambda: {"costs": [], "records": 0, "first": None, "last": None,
                                  "accounts": set()})
    for r in usage:
        if r["team"] != UNATTRIBUTED:
            continue
        g = groups[r["principal_id"]]
        g["costs"].append(r["cost_usd"])
        g["records"] += 1
        g["first"] = min(g["first"] or r["date"], r["date"])
        g["last"] = max(g["last"] or r["date"], r["date"])
        account = r.get("account_id") or parse_principal(r["principal_id"] or "")["account"]
        if account:
            g["accounts"].add(account)
    total = math.fsum(c for g in groups.values() for c in g["costs"])
    rows = []
    for pid, g in groups.items():
        amount = math.fsum(g["costs"])
        key, action = suggested_mapping(pid)
        rows.append({
            "principal_id": pid or NO_PRINCIPAL,
            "account_id": ", ".join(sorted(g["accounts"])),
            "amount": round(amount, MONEY_DP),
            "share_of_unattributed_pct": _pct(amount, total),
            "records": g["records"],
            "first_date": g["first"],
            "last_date": g["last"],
            "suggested_key": key,
            "suggested_action": action,
        })
    rows.sort(key=lambda r: (-r["amount"], r["principal_id"]))
    return rows[:limit] if limit else rows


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


def summarize(records, claude_code_billing="bedrock", data_label="user-supplied exports",
              cost_basis="unblended", generated_at=None):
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
    currency, currency_source = resolve_currency(records)

    warnings = []
    if currency_source == "assumed":
        warnings.append("line_item_currency_code was not exported, so amounts are assumed to "
                        "be USD. Add it to the export (see examples/athena_bedrock_export.sql).")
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
                    "included in the CUR totals above. Shown for cost by developer, team "
                    "and model, total tokens and session count only; NOT added to totals, "
                    "budgets, anomalies or FOCUS export.")
        else:
            note = ("Claude Code is billed through Amazon Bedrock, but no CUR file was supplied, "
                    "so this spend is not reflected in billed totals. Shown for breakdown only.")
    else:
        note = ("User declared Claude Code billed outside AWS (for example, direct API "
                "billing) and disjoint from the CUR; its cost IS included in the totals above. "
                "cost_usd should be the billed amount, not an estimate.")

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
        "currency": currency,
        "currency_source": currency_source,
        "cost_basis": cost_basis_summary(records, cost_basis),
        "freshness": freshness(records, generated_at),
        "unattributed_principals": unattributed_principals(usage),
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
