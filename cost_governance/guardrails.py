"""Guardrails: per-team monthly budget alerts, month-end forecast and daily anomalies.

Alerts only. Nothing here blocks, throttles or changes any workload.
All checks use billed usage only (additive records that are not credits,
refunds or taxes), so Claude Code telemetry in bedrock billing mode never
double-counts and a credit cannot mask or create an alert.

Every alert carries ``alert_date`` (the date the condition was first met) and
``alert_id``, a stable key for the condition (for example
``budget:platform:2026-11:80``) that stays the same across reruns, so a state
file can tell new alerts from ones already reported.
"""
import calendar
import json
import math
from collections import defaultdict
from datetime import date, timedelta

from .adapters import InputError

BUDGET_THRESHOLDS = (50, 80, 100)
SEVERITY = {50: "info", 80: "warning", 100: "critical"}
ANOMALY_MULTIPLE = 2.0
ANOMALY_MIN_USD = 25.0
ANOMALY_WINDOW_DAYS = 7


def money(value, currency="USD"):
    """Plain-text amount: "$1234.50" for USD, otherwise "EUR 1234.50"."""
    sign = "-" if value < 0 else ""
    if currency == "USD":
        return "%s$%.2f" % (sign, abs(value))
    return "%s %s%.2f" % (currency, sign, abs(value))


def load_budgets(path):
    """Budgets JSON: {"team": monthly_budget, ...}, in the export's currency."""
    if not path:
        return {}
    try:
        with open(path, encoding="utf-8-sig") as fh:
            data = json.load(fh)
    except UnicodeDecodeError as exc:
        raise InputError("%s: not UTF-8 encoded (%s)" % (path, exc.reason)) from None
    except ValueError as exc:
        raise InputError("%s: invalid JSON: %s" % (path, exc)) from None
    if not isinstance(data, dict):
        raise InputError("%s: expected an object {team: monthly_budget_usd}" % path)
    budgets = {}
    for team, value in data.items():
        if isinstance(value, bool) or not isinstance(value, (int, float)) \
                or not math.isfinite(value) or value <= 0:
            raise InputError("%s: budget for team %r must be a positive number" % (path, team))
        budgets[str(team)] = float(value)
    return budgets


def _usage(records):
    return [r for r in records if r["cost_additive"] and r.get("is_usage", True)]


def _daily_by_team(records):
    parts = defaultdict(list)
    for r in _usage(records):
        parts[(r["team"], r["date"])].append(r["cost_usd"])
    return {k: math.fsum(v) for k, v in parts.items()}


def _pct_of(spend, budget):
    # Rounded so float noise (0.1 * 10 = 0.9999999999999999) cannot miss a threshold.
    return round(100.0 * spend / budget, 6)


def data_days(records):
    return {r["date"] for r in _usage(records)}


def data_gaps(records):
    """Calendar-day ranges inside the input period with no billed usage rows at all."""
    days = sorted(data_days(records))
    gaps = []
    for prev, cur in zip(days, days[1:]):
        p, c = date.fromisoformat(prev), date.fromisoformat(cur)
        if (c - p).days > 1:
            gaps.append({"start": (p + timedelta(days=1)).isoformat(),
                         "end": (c - timedelta(days=1)).isoformat(),
                         "days": (c - p).days - 1})
    return gaps


def evaluate_budgets(records, budgets, currency="USD"):
    """One alert per (team, calendar month, threshold crossed), with the crossing date."""
    alerts = []
    by_team_month = defaultdict(list)
    for (team, d), spend in _daily_by_team(records).items():
        by_team_month[(team, d[:7])].append((d, spend))
    for (team, month) in sorted(by_team_month):
        budget = budgets.get(team)
        if not budget:
            continue
        running = []
        crossed = {}
        for d, spend in sorted(by_team_month[(team, month)]):
            running.append(spend)
            pct = _pct_of(math.fsum(running), budget)
            for t in BUDGET_THRESHOLDS:
                if t not in crossed and pct >= t:
                    crossed[t] = d
        month_total = math.fsum(running)
        for t in BUDGET_THRESHOLDS:
            if t in crossed:
                alerts.append({
                    "alert_id": "budget:%s:%s:%d" % (team, month, t),
                    "type": "budget",
                    "severity": SEVERITY[t],
                    "team": team,
                    "month": month,
                    "threshold_pct": t,
                    "alert_date": crossed[t],
                    "crossed_on": crossed[t],
                    "month_spend_usd": round(month_total, 2),
                    "budget_usd": round(budget, 2),
                    "pct_of_budget": round(100.0 * month_total / budget, 1),
                    "message": "%s reached %d%% of its %s monthly budget on %s "
                               "(%s of %s at end of data)"
                               % (team, t, month, crossed[t], money(month_total, currency),
                                  money(budget, currency)),
                })
    return alerts


def _month_projection(records):
    """(month, last_data_date, elapsed_days, days_in_month) for the latest month, or None
    when the data already covers that whole month."""
    days = sorted(data_days(records))
    if not days:
        return None
    last = date.fromisoformat(days[-1])
    month = days[-1][:7]
    days_in_month = calendar.monthrange(last.year, last.month)[1]
    if last.day >= days_in_month:
        return None
    first = date.fromisoformat(min(d for d in days if d[:7] == month))
    elapsed = (last - first).days + 1  # run-rate over the days the data covers
    return month, last.isoformat(), elapsed, days_in_month


def budget_status(records, budgets):
    """Spend vs. budget for every team-month with usage, with a linear month-end
    projection for the latest, incomplete month."""
    totals = defaultdict(list)
    for (team, d), spend in _daily_by_team(records).items():
        totals[(team, d[:7])].append(spend)
    proj = _month_projection(records)
    rows = []
    for (team, month) in sorted(totals):
        budget = budgets.get(team)
        spend = math.fsum(totals[(team, month)])
        projected = None
        if proj and month == proj[0]:
            projected = round(spend / proj[2] * proj[3], 2)
        rows.append({
            "team": team, "month": month, "spend_usd": round(spend, 2),
            "budget_usd": round(budget, 2) if budget else None,
            "pct_of_budget": round(100.0 * spend / budget, 1) if budget else None,
            "projected_month_end_usd": projected,
            "projected_pct_of_budget": (round(100.0 * projected / budget, 1)
                                        if budget and projected is not None else None),
        })
    return rows


def evaluate_forecast(records, budgets, currency="USD"):
    """Warn when a team's linear run-rate projects past 100% of this month's budget
    before it has actually crossed it."""
    proj = _month_projection(records)
    if not proj:
        return []
    month, last_day, elapsed, days_in_month = proj
    alerts = []
    for row in budget_status(records, budgets):
        if row["month"] != month or not row["budget_usd"]:
            continue
        spend, budget, projected = row["spend_usd"], row["budget_usd"], row["projected_month_end_usd"]
        if _pct_of(spend, budget) < 100 and projected is not None and projected > budget:
            alerts.append({
                "alert_id": "forecast:%s:%s" % (row["team"], month),
                "type": "forecast",
                "severity": "warning",
                "team": row["team"],
                "month": month,
                "alert_date": last_day,
                "date": last_day,
                "month_spend_usd": spend,
                "projected_month_end_usd": projected,
                "budget_usd": budget,
                "message": "%s is on pace for %s in %s, %.0f%% of its %s budget "
                           "(linear projection from %d of %d days)"
                           % (row["team"], money(projected, currency), month,
                              100.0 * projected / budget, money(budget, currency),
                              elapsed, days_in_month),
            })
    return alerts


def evaluate_anomalies(records, currency="USD"):
    """Flag a team-day whose spend exceeds 2x the trailing 7-day average and $25.

    The trailing window is the 7 calendar days before the day. A day is
    evaluated only when it and all 7 days before it are present in the input
    (some billed usage row exists for that date, for any team); days where a
    team has no rows count as $0 for that team. So the first 7 days of the
    data, and the 7 days after any gap in the data, are not evaluated —
    missing data is never mistaken for zero spend. Unattributed spend is
    evaluated as its own team.
    """
    daily = _daily_by_team(records)
    present = data_days(records)
    if not present:
        return []
    teams = sorted({t for t, _ in daily})
    alerts = []
    for day_iso in sorted(present):
        day = date.fromisoformat(day_iso)
        window = [(day - timedelta(days=k)).isoformat() for k in range(ANOMALY_WINDOW_DAYS, 0, -1)]
        if not all(w in present for w in window):
            continue
        for team in teams:
            spend = daily.get((team, day_iso), 0.0)
            avg = math.fsum(daily.get((team, w), 0.0) for w in window) / ANOMALY_WINDOW_DAYS
            baseline = max(avg, 0.0)
            if spend > ANOMALY_MULTIPLE * baseline and spend > ANOMALY_MIN_USD:
                alerts.append({
                    "alert_id": "anomaly:%s:%s" % (team, day_iso),
                    "type": "anomaly",
                    "severity": "warning",
                    "team": team,
                    "alert_date": day_iso,
                    "date": day_iso,
                    "spend_usd": round(spend, 2),
                    "trailing_7d_avg_usd": round(avg, 2),
                    "multiple": round(spend / baseline, 1) if baseline else None,
                    "message": ("%s spent %s on %s, %.1fx the trailing 7-day average of %s"
                                % (team, money(spend, currency), day_iso, spend / baseline,
                                   money(avg, currency))) if baseline else
                               ("%s spent %s on %s with no spend in the previous 7 days"
                                % (team, money(spend, currency), day_iso)),
                })
    alerts.sort(key=lambda a: (a["team"], a["date"]))
    return alerts


def evaluate(records, budgets, currency="USD"):
    return (evaluate_budgets(records, budgets, currency)
            + evaluate_forecast(records, budgets, currency)
            + evaluate_anomalies(records, currency))
