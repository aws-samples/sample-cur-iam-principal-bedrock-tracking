"""Command line entry point: ``python3 -m cost_governance {demo,report}``."""
import argparse
import json
import os
import sys
from datetime import date

from . import __version__, demo
from .adapters import CLAUDE_CODE_BILLING_MODES, InputError, read_claude_code_csv, read_cur_csv
from .alerts import filter_alerts_since, send_slack, validate_slack_webhook, write_alert_log
from .analysis import summarize
from .focus import export_focus
from .guardrails import budget_status, data_gaps, evaluate, load_budgets
from .identity import apply_identity, load_identity_map
from .report import render_html

SYNTHETIC_LABEL = "SYNTHETIC DEMO DATA"


def run_pipeline(cur=None, claude_code=None, identity_map=None, budgets=None, out="output",
                 claude_code_billing="bedrock", data_label="user-supplied exports",
                 synthetic=False, extra_product_codes=()):
    """Ingest -> map identities -> summarize -> guardrails -> write outputs."""
    records, ingest_stats = [], {}
    if cur:
        recs, ingest_stats["cur"] = read_cur_csv(cur, extra_product_codes)
        records += recs
    if claude_code:
        recs, ingest_stats["claude_code"] = read_claude_code_csv(claude_code, claude_code_billing)
        records += recs
    apply_identity(records, load_identity_map(identity_map))
    budget_map = load_budgets(budgets)

    summary = summarize(records, claude_code_billing, data_label)
    summary["ingest"] = ingest_stats
    summary["teams_without_budget"] = sorted(
        t for t in summary["by_team"] if t not in budget_map) if budget_map else []
    spent_lower = {t.lower(): t for t in summary["by_team"]}
    for key in sorted(budget_map):
        if key not in summary["by_team"] and key.lower() in spent_lower:
            summary["warnings"].append(
                "Budget key %r does not match team %r (budget keys are case-sensitive), "
                "so no budget alerts were evaluated for it." % (key, spent_lower[key.lower()]))
    summary["data_gaps"] = data_gaps(records)
    if not budget_map and summary["usage_usd"]:
        summary["warnings"].append("No budgets file was supplied, so only anomaly alerts "
                                   "were evaluated.")
    alerts = evaluate(records, budget_map)
    rows = budget_status(records, budget_map)

    os.makedirs(out, exist_ok=True)
    outputs = {name: os.path.join(out, name) for name in
               ("summary.json", "alerts.jsonl", "report.html", "focus_export.csv")}
    summary["focus_rows"] = export_focus(records, outputs["focus_export.csv"])
    with open(outputs["summary.json"], "w", encoding="utf-8") as fh:
        json.dump({"summary": summary, "budget_status": rows, "alerts": alerts}, fh, indent=2)
        fh.write("\n")
    write_alert_log(alerts, outputs["alerts.jsonl"], data_label)
    with open(outputs["report.html"], "w", encoding="utf-8") as fh:
        fh.write(render_html(summary, alerts, rows, synthetic=synthetic))
    return summary, alerts, outputs


def _usd(v):
    if 0 < abs(v) < 0.005:
        return "<$0.01" if v > 0 else ">-$0.01"
    return ("-$" if v < 0 else "$") + "%.2f" % abs(v)


def _print_result(summary, alerts, outputs):
    print("Data: %s" % summary["data_label"])
    for w in summary["warnings"]:
        print("warning: %s" % w, file=sys.stderr)
    print("Billed spend (net): %s  usage %s  credits/adjustments %s"
          % (_usd(summary["billed_total_usd"]), _usd(summary["usage_usd"]),
             _usd(summary["adjustments_usd"])))
    print("Attribution of usage: attributed %.1f%%  unattributed %.1f%% ($%.2f)"
          % (summary["attributed_pct"], summary["unattributed_pct"],
             summary["unattributed_usd"]))
    cc = summary["claude_code"]
    if cc["record_count"]:
        print("Claude Code reported cost: $%.2f (billing mode %s, %s)"
              % (cc["reported_cost_usd"], cc["billing_mode"],
                 "added to totals" if cc["additive"] else "NOT added to totals"))
    print("Alerts: %d" % len(alerts))
    for a in alerts:
        print("  [%s] %s" % (a["severity"], a["message"]))
    for path in outputs.values():
        print("Wrote %s" % path)


def build_parser():
    ap = argparse.ArgumentParser(
        prog="python3 -m cost_governance",
        description="Amazon Bedrock + Claude Code cost attribution and budget alerts. "
                    "Reports and alerts only; never blocks workloads.")
    ap.add_argument("--version", action="version", version=__version__)
    sub = ap.add_subparsers(dest="cmd")

    d = sub.add_parser("demo", help="generate SYNTHETIC data and run the full pipeline")
    d.add_argument("--out", default="demo-output", help="output directory (default: demo-output)")

    r = sub.add_parser("report", help="run on your own exports")
    r.add_argument("--cur", help="Amazon Athena CSV export of CUR 2.0 Amazon Bedrock rows")
    r.add_argument("--claude-code", help="Claude Code usage CSV in the toolkit import format")
    r.add_argument("--claude-code-billing", choices=CLAUDE_CODE_BILLING_MODES, default="bedrock",
                   help="bedrock (default): Claude Code is billed through Amazon Bedrock, so its "
                        "cost is already in the CUR and is reported separately, never added. "
                        "anthropic: billed outside AWS and disjoint from the CUR; added to totals.")
    r.add_argument("--identity-map", help="CSV: principal_id,team,project[,developer]")
    r.add_argument("--budgets", help='JSON: {"team": monthly_budget_usd}')
    r.add_argument("--out", default="output", help="output directory (default: output)")
    r.add_argument("--extra-product-code", action="append", default=[], metavar="CODE",
                   help="additional line_item_product_code to treat as Amazon Bedrock "
                        "(repeatable). Skipped codes are listed in summary.json.")
    r.add_argument("--slack-webhook",
                   help="optional https://hooks.slack.com/services/... URL; posts one alert "
                        "summary. This is the only network call the toolkit makes.")
    r.add_argument("--notify-since", metavar="YYYY-MM-DD",
                   help="with --slack-webhook: only post alerts dated on or after this day "
                        "(use for scheduled runs so earlier alerts are not re-sent). "
                        "alerts.jsonl always contains every alert.")
    return ap


def main(argv=None):
    ap = build_parser()
    args = ap.parse_args(argv)
    if not args.cmd:
        ap.print_help()
        return 2
    try:
        if args.cmd == "demo":
            paths = demo.generate(os.path.join(args.out, "demo-data"))
            summary, alerts, outputs = run_pipeline(
                cur=paths["cur"], claude_code=paths["claude_code"],
                identity_map=paths["identity_map"], budgets=paths["budgets"], out=args.out,
                claude_code_billing="bedrock", data_label=SYNTHETIC_LABEL, synthetic=True)
            _print_result(summary, alerts, outputs)
            return 0

        if not args.cur and not args.claude_code:
            ap.error("provide --cur and/or --claude-code")
        if args.slack_webhook:
            try:
                validate_slack_webhook(args.slack_webhook)
            except ValueError as exc:
                ap.error(str(exc))
        if args.notify_since:
            if not args.slack_webhook:
                ap.error("--notify-since only applies with --slack-webhook")
            try:
                args.notify_since = date.fromisoformat(args.notify_since).isoformat()
            except ValueError:
                ap.error("--notify-since must be a date in YYYY-MM-DD format")
        summary, alerts, outputs = run_pipeline(
            cur=args.cur, claude_code=args.claude_code, identity_map=args.identity_map,
            budgets=args.budgets, out=args.out, claude_code_billing=args.claude_code_billing,
            extra_product_codes=args.extra_product_code)
        _print_result(summary, alerts, outputs)
    except (InputError, OSError) as exc:
        print("error: %s" % exc, file=sys.stderr)
        return 2

    to_send = alerts
    if args.slack_webhook and args.notify_since:
        to_send = filter_alerts_since(alerts, args.notify_since)
        print("%d of %d alert(s) dated on or after %s" % (len(to_send), len(alerts),
                                                         args.notify_since))
    if args.slack_webhook and to_send:
        try:
            send_slack(to_send, args.slack_webhook, summary["data_label"])
            print("Posted alert summary to Slack.")
        except RuntimeError as exc:
            print("warning: %s (outputs were still written)" % exc, file=sys.stderr)
            return 3
    return 0


if __name__ == "__main__":
    sys.exit(main())
