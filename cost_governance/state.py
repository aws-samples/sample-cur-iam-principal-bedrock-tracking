"""Alert state between runs: which alerts were already reported or posted.

A scheduled daily run re-reads the whole export (so CUR revisions to recent
days are picked up) and recomputes every alert. The state file records each
alert's stable ``alert_id`` so that only new conditions are posted to Slack,
and so that an alert that no longer holds after a CUR revision is reported
as retracted instead of silently disappearing.

The file is plain JSON written atomically next to its final path. It holds
team names, dates and alert messages, so store it with the reports.
"""
import json
import os
import re
import tempfile
from datetime import date, timedelta

from .adapters import InputError
from .guardrails import ANOMALY_WINDOW_DAYS

STATE_VERSION = 1
_DAY_RE = re.compile(r"\d{4}-\d{2}-\d{2}")  # used with fullmatch
_MONTH_RE = re.compile(r"\d{4}-\d{2}")  # used with fullmatch


def new_state():
    return {"version": STATE_VERSION, "alerts": {}}


def load_state(path):
    """Load a state file, or return an empty state when the file does not exist yet."""
    if not os.path.exists(path):
        return new_state()
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
    except UnicodeDecodeError as exc:
        raise InputError("%s: not UTF-8 encoded (%s)" % (path, exc.reason)) from None
    except ValueError as exc:
        raise InputError("%s: invalid JSON in state file: %s" % (path, exc)) from None
    if not isinstance(data, dict) or data.get("version") != STATE_VERSION \
            or not isinstance(data.get("alerts"), dict) \
            or not all(isinstance(k, str) and isinstance(v, dict)
                       for k, v in data["alerts"].items()):
        raise InputError("%s: not a cost_governance state file (version %d)"
                         % (path, STATE_VERSION))
    return data


def _could_recur(entry, period_start, period_end, data_days):
    """True when this run would have produced the alert again if it still held.

    An alert is only retracted when the current data could have reproduced
    it; otherwise (it fell outside the export window, or it is a forecast)
    it is left alone rather than reported as wrong.
    """
    d = entry.get("alert_date")
    if not (isinstance(d, str) and _DAY_RE.fullmatch(d) and period_start and period_end
            and period_start <= d <= period_end):
        return False  # also covers hand-edited entries with unexpected values
    month = entry.get("month")
    if not (isinstance(month, str) and _MONTH_RE.fullmatch(month)):
        month = d[:7]
    kind = entry.get("type")
    if kind == "anomaly":
        # Needs the day and its full trailing window in this run's data.
        try:
            day = date.fromisoformat(d)
        except ValueError:
            return False
        return all((day - timedelta(days=k)).isoformat() in data_days
                   for k in range(ANOMALY_WINDOW_DAYS + 1))
    if kind == "budget":
        # Needs the whole month from its first day, or the running total is short.
        return month > period_start[:7] or period_start == month + "-01"
    # Forecasts are never retracted: a run-rate projection moves with every
    # day of data, and retracting it would post the same forecast again each
    # time the projection recrosses the budget. A forecast is posted once per
    # team and month.
    return False


def classify(alerts, state, period_start, period_end, data_days=()):
    """Mark each alert ``new`` or ``previously_reported`` (in place) and return the
    alerts retracted since the last run.

    An alert is retracted when the state has it, this run no longer
    produces it, and this run's data could have produced it (for example, a
    CUR revision lowered a day's spend below the anomaly threshold). Alerts
    that merely fell outside the export window, and forecasts, are left
    alone. period_start and period_end should span the billed usage days.
    """
    current = {a["alert_id"] for a in alerts}
    for a in alerts:
        entry = state["alerts"].get(a["alert_id"])
        a["status"] = "previously_reported" if entry and not entry.get("retracted_at") \
            else "new"
    data_days = set(data_days)
    retracted = []
    for alert_id, entry in sorted(state["alerts"].items()):
        if alert_id not in current and not entry.get("retracted_at") \
                and _could_recur(entry, period_start, period_end, data_days):
            retracted.append({"alert_id": alert_id, "alert_date": entry.get("alert_date"),
                              "last_message": entry.get("last_message", "")})
    return retracted


def pending_notification(alerts, state):
    """Alerts that have never been posted (new, or reported earlier without a post)."""
    return [a for a in alerts
            if not (state["alerts"].get(a["alert_id"]) or {}).get("notified_at")
            or (state["alerts"].get(a["alert_id"]) or {}).get("retracted_at")]


def pending_retractions(state):
    """Retractions recorded but not yet posted."""
    return [{"alert_id": k, "alert_date": v.get("alert_date"),
             "last_message": v.get("last_message", "")}
            for k, v in sorted(state["alerts"].items())
            if v.get("retracted_at") and v.get("notified_at")
            and not v.get("retraction_notified_at")]


def update_state(state, alerts, retracted, now, notified_ids=(), retraction_ids=()):
    """Record this run's alerts and retractions.

    notified_ids / retraction_ids were posted successfully in this run.
    """
    notified_ids, retraction_ids = set(notified_ids), set(retraction_ids)
    for a in alerts:
        entry = state["alerts"].setdefault(a["alert_id"], {"first_seen": now})
        if entry.get("retracted_at"):
            # Reappeared after a retraction: treat as a fresh condition.
            entry.pop("retracted_at")
            entry.pop("notified_at", None)
            entry.pop("retraction_notified_at", None)
            entry["first_seen"] = now
        entry["alert_date"] = a.get("alert_date")
        entry["type"] = a.get("type")
        entry["team"] = a.get("team")
        entry["month"] = a.get("month") or (a.get("alert_date") or "")[:7]
        entry["last_seen"] = now
        entry["last_message"] = a.get("message", "")
        if a["alert_id"] in notified_ids:
            entry["notified_at"] = now
    for r in retracted:
        state["alerts"][r["alert_id"]]["retracted_at"] = now
    for alert_id in retraction_ids:
        if alert_id in state["alerts"]:
            state["alerts"][alert_id]["retraction_notified_at"] = now
    return state


def save_state(state, path):
    """Write atomically: a crash mid-write leaves the previous file intact."""
    directory = os.path.dirname(os.path.abspath(path))
    fd, tmp = tempfile.mkstemp(prefix=".state-", suffix=".json", dir=directory)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(state, fh, indent=2, sort_keys=True)
            fh.write("\n")
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise
