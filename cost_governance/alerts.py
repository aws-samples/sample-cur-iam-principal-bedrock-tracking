"""Alert outputs: JSON-lines log and an optional Slack incoming webhook.

The Slack webhook is the toolkit's only network call. It runs only when the
user passes --slack-webhook explicitly; the demo never sends anything. The
webhook URL is a secret and is never printed, logged or included in errors.
"""
import json
import re
import urllib.request
from urllib.parse import urlsplit

from .report import neutralize

SLACK_HOST = "hooks.slack.com"
SLACK_PATH_PREFIXES = ("/services/", "/triggers/", "/workflows/")
MAX_SLACK_LINES = 25
_URL_SAFE = re.compile(r"[A-Za-z0-9._~:/?#\[\]@!$&'()*+,;=%-]+")  # used with fullmatch


def write_alert_log(alerts, path, data_label):
    with open(path, "w", encoding="utf-8") as fh:
        for a in alerts:
            fh.write(json.dumps(dict(a, data_label=data_label), sort_keys=True) + "\n")


def validate_slack_webhook(url):
    """Accept only https://hooks.slack.com/{services,triggers,workflows}/... URLs.

    Returns the URL or raises ValueError. The error message never contains
    the URL.
    """
    message = ("Slack webhook must be an https://%s/services/... URL with no spaces "
               "or credentials" % SLACK_HOST)
    url = url or ""
    if not _URL_SAFE.fullmatch(url):
        raise ValueError(message)
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError:
        raise ValueError(message) from None
    if parts.scheme != "https" or parts.hostname != SLACK_HOST or port not in (None, 443) \
            or parts.username or parts.password or parts.fragment \
            or not parts.path.startswith(SLACK_PATH_PREFIXES):
        raise ValueError(message)
    return url


def filter_alerts_since(alerts, since):
    """Alerts whose alert_date is on or after since (ISO date)."""
    return [a for a in alerts if a.get("alert_date", "") >= since]


def _slack_escape(text):
    # Slack mrkdwn control characters (stops a team name like <!channel> from
    # pinging) and display-spoofing characters (see report.neutralize).
    text = "\n".join(neutralize(line) for line in text.split("\n"))
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def slack_payload(alerts, data_label, data_through=None, retractions=()):
    retractions = list(retractions)
    lines = ["GenAI cost guardrails (%s): %d alert(s)%s%s"
             % (data_label, len(alerts),
                ", %d retraction(s)" % len(retractions) if retractions else "",
                ", data through %s" % data_through if data_through else "")]
    order = {"critical": 0, "warning": 1, "info": 2}
    for a in sorted(alerts, key=lambda a: order.get(a["severity"], 3))[:MAX_SLACK_LINES]:
        lines.append("- [%s] %s" % (a["severity"], a["message"]))
    if len(alerts) > MAX_SLACK_LINES:
        lines.append("...and %d more (see alerts.jsonl)" % (len(alerts) - MAX_SLACK_LINES))
    for r in retractions[:MAX_SLACK_LINES]:
        lines.append("- [retracted] no longer holds with the current data: %s"
                     % (r.get("last_message") or r.get("alert_id", "")))
    if len(retractions) > MAX_SLACK_LINES:
        lines.append("...and %d more retraction(s) (see the report)"
                     % (len(retractions) - MAX_SLACK_LINES))
    return {"text": _slack_escape("\n".join(lines))}


def send_slack(alerts, url, data_label, timeout=10, data_through=None, retractions=()):
    """POST one summary message. Raises RuntimeError; never echoes the URL."""
    validate_slack_webhook(url)
    body = json.dumps(slack_payload(alerts, data_label, data_through, retractions)).encode("utf-8")
    req = urllib.request.Request(url, data=body, method="POST",
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:  # nosec B310 - https host allowlisted above
            status = resp.status
    except Exception as exc:  # any failure: report the type only, never the URL
        code = getattr(exc, "code", None)
        if isinstance(code, int):
            raise RuntimeError("Slack webhook returned HTTP %d" % code) from None
        # "from None" keeps the original exception (which may contain the URL)
        # out of any printed traceback.
        raise RuntimeError("Slack webhook request failed (%s)" % exc.__class__.__name__) from None
    if status >= 300:
        raise RuntimeError("Slack webhook returned HTTP %d" % status)
