"""Command line entry point: ``python3 -m cost_governance {demo,report}``."""
import argparse
import csv
import json
import os
import sys
from collections import defaultdict
from datetime import date, datetime, timezone

from . import __version__, demo
from .adapters import (CLAUDE_CODE_BILLING_MODES, COST_BASES, InputError, read_claude_code_csv,
                       read_cur_csv)
from .alerts import filter_alerts_since, send_slack, validate_slack_webhook, write_alert_log
from .analysis import summarize
from .focus import export_focus, safe_cell
from .guardrails import budget_status, data_days, data_gaps, evaluate, load_budgets, money
from .identity import apply_identity, load_identity_map
from .reconcile import load_reference, reconcile
from .report import render_html
from .state import (classify, load_state, pending_notification, pending_retractions, save_state,
                    update_state)

SYNTHETIC_LABEL = "SYNTHETIC DEMO DATA"
OUTPUT_FILES = ("summary.json", "alerts.jsonl", "report.html", "focus_export.csv",
                "unmapped_principals.csv")
UNMAPPED_COLUMNS = ("principal_id", "team", "project", "developer", "observed_principals",
                    "account_id", "amount", "currency", "suggested_action")


def utc_now():
    """ISO UTC timestamp; SOURCE_DATE_EPOCH (reproducible-builds convention) overrides it."""
    epoch = os.environ.get("SOURCE_DATE_EPOCH")
    moment = datetime.fromtimestamp(int(epoch), timezone.utc) if epoch and epoch.isdigit() \
        else datetime.now(timezone.utc)
    return moment.replace(microsecond=0).strftime("%Y-%m-%dT%H:%M:%SZ")


def write_unmapped(rows, path, currency):
    """Identity-map rows to fill in: one per suggested key, with the evidence beside it.

    The first four columns are the identity map format. Fill in team (and
    project), then copy those four columns into your identity map, or pass
    this file itself as --identity-map (extra columns named in the header
    are ignored).
    """
    grouped = defaultdict(lambda: {"amount": 0.0, "principals": [], "accounts": set(),
                                   "action": ""})
    for r in rows:
        if not r["suggested_key"]:
            continue  # no principal: nothing to map
        g = grouped[r["suggested_key"]]
        g["amount"] += r["amount"]
        g["principals"].append(r["principal_id"])
        g["accounts"].update(a for a in r["account_id"].split(", ") if a)
        g["action"] = g["action"] or r["suggested_action"]
    with open(path, "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(UNMAPPED_COLUMNS)
        for key, g in sorted(grouped.items(), key=lambda kv: (-kv[1]["amount"], kv[0])):
            w.writerow([safe_cell(key), "", "", "", safe_cell("; ".join(sorted(g["principals"]))),
                        safe_cell(", ".join(sorted(g["accounts"]))), "%.6f" % g["amount"],
                        currency, safe_cell(g["action"])])
    return len(grouped)


def run_pipeline(cur=None, claude_code=None, identity_map=None, budgets=None, out="output",
                 claude_code_billing="bedrock", data_label="user-supplied exports",
                 synthetic=False, extra_product_codes=(), cost_basis="unblended",
                 reference=None, state_file=None, generated_at=None):
    """Ingest -> map identities -> summarize -> guardrails -> write outputs.

    With state_file, each alert is marked new or previously_reported, alerts
    that no longer hold are listed as retracted, and the state file is
    updated (Slack notifications are recorded by the caller).
    """
    generated_at = generated_at or utc_now()
    records, ingest_stats = [], {}
    if cur:
        recs, ingest_stats["cur"] = read_cur_csv(cur, extra_product_codes, cost_basis)
        records += recs
    if claude_code:
        recs, ingest_stats["claude_code"] = read_claude_code_csv(claude_code, claude_code_billing)
        records += recs
    apply_identity(records, load_identity_map(identity_map))
    budget_map = load_budgets(budgets)

    summary = summarize(records, claude_code_billing, data_label, cost_basis, generated_at)
    summary["ingest"] = ingest_stats
    currency = summary["currency"]
    blank_net = ingest_stats.get("cur", {}).get("rows_without_net_cost", 0)
    if blank_net:
        summary["warnings"].append(
            "%d CUR row(s) have an empty line_item_net_unblended_cost, so the after-discount "
            "total is not shown and not reconciled." % blank_net)
    summary["reconciliation"] = None
    if reference:
        if not cur:
            raise InputError("--reconcile needs --cur")
        summary["reconciliation"] = reconcile(records, load_reference(reference),
                                              ingest_stats["cur"]["columns"])
        if summary["reconciliation"]["status"] != "match":
            summary["warnings"].append(
                "Reconciliation found %d difference(s) between the export and the reference "
                "totals; see the reconciliation section."
                % summary["reconciliation"]["difference_count"])
    behind = summary["freshness"]["teams_behind"]
    if behind:
        summary["warnings"].append(
            "Some teams have no usage rows on the latest data date (%s): %s. This can be "
            "real inactivity or incomplete data; the export cannot tell them apart."
            % (summary["freshness"]["data_through"], ", ".join(behind)))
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
    alerts = evaluate(records, budget_map, currency)
    rows = budget_status(records, budget_map)

    state = None
    summary["retracted_alerts"] = []
    if state_file:
        state = load_state(state_file)
        billed_days = sorted(data_days(records))  # Claude Code telemetry is not billed
        summary["retracted_alerts"] = classify(
            alerts, state, billed_days[0] if billed_days else None,
            billed_days[-1] if billed_days else None, billed_days)
        pending = pending_notification(alerts, state)
        update_state(state, alerts, summary["retracted_alerts"], generated_at)
        state_ctx = {"state": state, "path": state_file, "pending": pending,
                     "retractions": pending_retractions(state), "now": generated_at}
    else:
        state_ctx = None

    os.makedirs(out, exist_ok=True)
    outputs = {name: os.path.join(out, name) for name in OUTPUT_FILES}
    summary["focus_rows"] = export_focus(records, outputs["focus_export.csv"])
    summary["unmapped_suggestions"] = write_unmapped(
        summary["unattributed_principals"], outputs["unmapped_principals.csv"], currency)
    with open(outputs["summary.json"], "w", encoding="utf-8") as fh:
        json.dump({"summary": summary, "budget_status": rows, "alerts": alerts}, fh, indent=2)
        fh.write("\n")
    write_alert_log(alerts, outputs["alerts.jsonl"], data_label)
    with open(outputs["report.html"], "w", encoding="utf-8") as fh:
        fh.write(render_html(summary, alerts, rows, synthetic=synthetic))
    if state_ctx:
        save_state(state, state_file)
    summary["_state"] = state_ctx  # not serialized; used by main() for Slack bookkeeping
    return summary, alerts, outputs


def _usd(v, currency="USD"):
    if 0 < abs(v) < 0.005:
        return ("<" if v > 0 else ">-") + money(0.01, currency)
    return money(v, currency)


def _print_result(summary, alerts, outputs):
    c = summary["currency"]
    f = summary["freshness"]
    print("Data: %s" % summary["data_label"])
    print("Data through: %s  Report generated: %s" % (f["data_through"], f["generated_at"]))
    for w in summary["warnings"]:
        print("warning: %s" % w, file=sys.stderr)
    basis = summary["cost_basis"]["basis"]
    print("Billed spend (%s cost, incl. adjustments): %s  usage %s  credits/adjustments %s"
          % (basis, _usd(summary["billed_total_usd"], c), _usd(summary["usage_usd"], c),
             _usd(summary["adjustments_usd"], c)))
    net = summary["cost_basis"]["net_unblended"]
    if net and basis != "net":
        print("After-discount (line_item_net_unblended_cost) total: %s" % _usd(net["total"], c))
    print("Attribution of usage: attributed %.1f%%  unattributed %.1f%% (%s)"
          % (summary["attributed_pct"], summary["unattributed_pct"],
             _usd(summary["unattributed_usd"], c)))
    if summary.get("reconciliation"):
        rec = summary["reconciliation"]
        print("Reconciliation with reference totals: %s (%d difference(s))"
              % (rec["status"].upper(), rec["difference_count"]))
    cc = summary["claude_code"]
    if cc["record_count"]:
        print("Claude Code reported cost: $%.2f (billing mode %s, %s)"
              % (cc["reported_cost_usd"], cc["billing_mode"],
                 "added to totals" if cc["additive"] else "NOT added to totals"))
    new = sum(1 for a in alerts if a.get("status") == "new")
    print("Alerts: %d" % len(alerts) + ("  (%d new since the last run)" % new
                                        if summary.get("_state") else ""))
    for a in alerts:
        tag = " (new)" if a.get("status") == "new" and summary.get("_state") else ""
        print("  [%s] %s%s" % (a["severity"], a["message"], tag))
    for r in summary.get("retracted_alerts", []):
        print("  [retracted] %s (no longer holds with the current data)" % r["last_message"])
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
    r.add_argument("--budgets", help='JSON: {"team": monthly_budget}, in the export currency')
    r.add_argument("--cost-basis", choices=COST_BASES, default="unblended",
                   help="amount used for attribution, budgets and alerts: unblended "
                        "(line_item_unblended_cost, default) or net "
                        "(line_item_net_unblended_cost, after discounts; must be exported)")
    r.add_argument("--reconcile", metavar="FILE",
                   help="reference totals CSV from examples/athena_reconcile_totals.sql; the "
                        "report shows whether the export matches it")
    r.add_argument("--state-file", metavar="FILE",
                   help="JSON file kept between scheduled runs: marks alerts new or previously "
                        "reported, lists retracted alerts, and posts each alert to Slack once")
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
                claude_code_billing="bedrock", data_label=SYNTHETIC_LABEL, synthetic=True,
                reference=paths["reference"])
            summary.pop("_state", None)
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
            extra_product_codes=args.extra_product_code, cost_basis=args.cost_basis,
            reference=args.reconcile, state_file=args.state_file)
        _print_result(summary, alerts, outputs)
    except (InputError, OSError) as exc:
        print("error: %s" % exc, file=sys.stderr)
        return 2

    state_ctx = summary.pop("_state", None)
    to_send = state_ctx["pending"] if state_ctx else alerts
    retractions = state_ctx["retractions"] if state_ctx else []
    if args.slack_webhook and args.notify_since:
        to_send = filter_alerts_since(to_send, args.notify_since)
        print("%d alert(s) to post dated on or after %s" % (len(to_send), args.notify_since))
    if args.slack_webhook and state_ctx:
        print("%d alert(s) and %d retraction(s) not yet posted" % (len(to_send), len(retractions)))
    if args.slack_webhook and (to_send or retractions):
        try:
            send_slack(to_send, args.slack_webhook, summary["data_label"],
                       data_through=summary["freshness"]["data_through"],
                       retractions=retractions)
            print("Posted alert summary to Slack.")
        except RuntimeError as exc:
            print("warning: %s (outputs were still written)" % exc, file=sys.stderr)
            return 3
        if state_ctx:
            update_state(state_ctx["state"], to_send, [], state_ctx["now"],
                         notified_ids=[a["alert_id"] for a in to_send],
                         retraction_ids=[r["alert_id"] for r in retractions])
            try:
                save_state(state_ctx["state"], state_ctx["path"])
            except OSError as exc:
                print("warning: posted to Slack but could not update the state file (%s); "
                      "the same alerts may be posted again" % exc, file=sys.stderr)
                return 3
    return 0


if __name__ == "__main__":
    sys.exit(main())
