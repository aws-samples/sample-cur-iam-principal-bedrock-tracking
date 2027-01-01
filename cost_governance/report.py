"""Self-contained HTML report.

Every value that came from an input file is HTML-escaped at the point it
is written into markup. The page has no scripts, no external resources and
no links built from data; a Content-Security-Policy blocks everything but
the inline stylesheet.
"""
import re
from html import escape as _html_escape

# Bidirectional overrides/isolates and other control characters can make a
# value display differently from what it is (for example a disguised
# developer or team name). They are replaced with U+FFFD before escaping.
_UNSAFE_CHARS = re.compile("[\x00-\x08\x0b-\x1f\x7f-\x9f\u200e\u200f\u202a-\u202e\u2066-\u2069]")


def neutralize(text):
    return _UNSAFE_CHARS.sub("\ufffd", text)


def escape(value, quote=True):
    """HTML-escape a value for the report, after neutralizing unsafe characters."""
    return _html_escape(neutralize(str(value)), quote=quote)

CSS = """
body{font-family:system-ui,-apple-system,Segoe UI,sans-serif;margin:2rem auto;max-width:1000px;
color:#1d2433;padding:0 1rem}
h1{font-size:1.5rem;margin-bottom:.25rem}h2{font-size:1.1rem;margin-top:2rem}
.sub{color:#5b6475;margin-top:0}
.banner{background:#fff4ce;border:1px solid #e0c060;padding:.6rem .9rem;border-radius:4px;
font-weight:600}
.note{background:#eef3fb;border:1px solid #c5d4ee;padding:.6rem .9rem;border-radius:4px}
.kpis{display:flex;flex-wrap:wrap;gap:1rem;margin:1rem 0}
.kpi{border:1px solid #d6dae2;border-radius:4px;padding:.6rem .9rem;min-width:9rem}
.kpi span{display:block;color:#5b6475;font-size:.85rem}.kpi b{font-size:1.4rem}
table{border-collapse:collapse;margin:.5rem 0 1rem;font-size:.9rem}
th,td{border:1px solid #d6dae2;padding:.3rem .6rem;text-align:left;vertical-align:top}
th{background:#f4f6f9}td.n{text-align:right;font-variant-numeric:tabular-nums}
.critical{color:#a4000f;font-weight:600}.warning{color:#8a5300;font-weight:600}
.cols{display:grid;grid-template-columns:repeat(auto-fit,minmax(300px,1fr));gap:0 2rem}
.nw{white-space:nowrap}
footer{margin-top:2.5rem;color:#5b6475;font-size:.85rem}
"""


def _money(v):
    if v is None:
        return "—"
    if 0 < abs(v) < 0.005:
        return "<$0.01" if v > 0 else ">-$0.01"
    return ("-$" if v < 0 else "$") + "{:,.2f}".format(abs(v))


def _table(headers, rows, numeric=()):
    head = "".join("<th>%s</th>" % escape(h) for h in headers)
    body = []
    for row in rows:
        cells = []
        for i, v in enumerate(row):
            cls = ' class="n"' if i in numeric else ""
            cells.append("<td%s>%s</td>" % (cls, escape(str(v))))
        body.append("<tr>%s</tr>" % "".join(cells))
    if not body:
        body.append('<tr><td colspan="%d">None</td></tr>' % len(headers))
    return "<table><tr>%s</tr>%s</table>" % (head, "".join(body))


def _spend_table(label, mapping, total, limit=None):
    items = list(mapping.items())
    shown = items[:limit] if limit else items
    rows = [(k, _money(v), "%.1f%%" % (100.0 * v / total) if total else "—") for k, v in shown]
    html = _table([label, "Spend", "Share"], rows, numeric=(1, 2))
    if limit and len(items) > limit:
        html += "<p class=\"sub\">Top %d of %d shown; full list in summary.json.</p>" % (
            limit, len(items))
    return html


def _pct_cell(v):
    return "—" if v is None else "%.1f%%" % v


def render_html(summary, alerts, budget_rows, synthetic=False):
    s = summary
    usage = s["usage_usd"]
    title = "GenAI cost attribution report"
    parts = [
        "<!DOCTYPE html><html lang=\"en\"><head><meta charset=\"utf-8\">",
        "<meta http-equiv=\"Content-Security-Policy\" "
        "content=\"default-src 'none'; style-src 'unsafe-inline'\">",
        "<meta name=\"viewport\" content=\"width=device-width,initial-scale=1\">",
        "<title>%s%s</title><style>%s</style></head><body>"
        % (escape(title), " (SYNTHETIC DEMO DATA)" if synthetic else "", CSS),
        "<h1>%s</h1>" % escape(title),
        "<p class=\"sub\">Period %s to %s &middot; Data: %s</p>"
        % (escape(str(s["period"]["start"])), escape(str(s["period"]["end"])),
           escape(s["data_label"])),
    ]
    if synthetic:
        parts.append("<p class=\"banner\">SYNTHETIC DEMO DATA. Generated deterministically for "
                     "illustration. These figures do not describe any real customer, team "
                     "or account.</p>")
    for w in s.get("warnings", []):
        parts.append("<p class=\"banner\">Warning: %s</p>" % escape(w))

    critical = sum(1 for a in alerts if a["severity"] == "critical")
    records = "{:,}".format(s["billed_record_count"])
    if s["claude_code_record_count"] and not s["claude_code"]["additive"]:
        records += " (+{:,} Claude Code, not billed)".format(s["claude_code_record_count"])
    kpis = [("Billed spend (net)", _money(s["billed_total_usd"]))]
    if s["adjustments_usd"]:
        kpis += [("Usage", _money(usage)), ("Credits/adjustments", _money(s["adjustments_usd"]))]
    kpis += [
        ("Attributed (of usage)", "%.1f%%" % s["attributed_pct"]),
        ("Unattributed", "%.1f%% (%s)" % (s["unattributed_pct"], _money(s["unattributed_usd"]))),
        ("Alerts", "%d (%d critical)" % (len(alerts), critical)),
        ("Billed records", records),
    ]
    parts.append("<div class=\"kpis\">")
    for label, value in kpis:
        parts.append("<div class=\"kpi\"><span>%s</span><b>%s</b></div>"
                     % (escape(label), escape(value)))
    parts.append("</div>")

    parts.append("<h2>Guardrail alerts</h2>")
    parts.append("<p class=\"sub\">Alerts only. This toolkit never blocks or throttles "
                 "workloads.</p>")
    head = "".join("<th>%s</th>" % h for h in ("Severity", "Type", "Team", "Date", "Detail"))
    body = "".join(
        "<tr><td class=\"%s\">%s</td><td>%s</td><td>%s</td><td class=\"nw\">%s</td><td>%s</td></tr>"
        % (a["severity"] if a["severity"] in ("critical", "warning") else "",
           escape(a["severity"]), escape(a["type"]), escape(a["team"]),
           escape(str(a.get("alert_date"))), escape(a["message"]))
        for a in alerts) or "<tr><td colspan=\"5\">No alerts</td></tr>"
    parts.append("<table><tr>%s</tr>%s</table>" % (head, body))

    parts.append("<h2>Monthly budget status</h2>")
    parts.append(_table(
        ["Team", "Month", "Spend", "Budget", "% of budget", "Projected month-end",
         "Projected %"],
        [(r["team"], r["month"], _money(r["spend_usd"]), _money(r["budget_usd"]),
          _pct_cell(r["pct_of_budget"]), _money(r["projected_month_end_usd"]),
          _pct_cell(r["projected_pct_of_budget"]))
         for r in budget_rows], numeric=(2, 3, 4, 5, 6)))
    parts.append("<p class=\"sub\">Projection is a linear run-rate for the latest month in "
                 "the data when that month is incomplete.</p>")
    if s.get("data_gaps"):
        parts.append("<p class=\"note\">Data gaps (no billed usage rows): %s. Anomaly detection "
                     "skips the 7 days after each gap.</p>"
                     % escape(", ".join("%s to %s" % (g["start"], g["end"])
                                        for g in s["data_gaps"])))

    weeks = s.get("by_week", [])
    if weeks:
        teams = list(s["by_team"])
        parts.append("<h2>Spend by week</h2>")
        parts.append(_table(
            ["Week of (Mon)"] + teams + ["Total"],
            [[w["week_start"] + (" (partial)" if w["partial_week"] else "")]
             + [_money(w["by_team"].get(t, 0.0)) for t in teams] + [_money(w["total_usd"])]
             for w in weeks], numeric=tuple(range(1, len(teams) + 2))))
        last = weeks[-1]
        parts.append("<h3>Top developers, week of %s%s</h3>%s"
                     % (escape(last["week_start"]), " (partial)" if last["partial_week"] else "",
                        _spend_table("Developer", last["by_developer"], last["total_usd"],
                                     limit=10)))

    parts.append("<div class=\"cols\"><div><h2>Spend by team</h2>%s</div>"
                 % _spend_table("Team", s["by_team"], usage))
    parts.append("<div><h2>Spend by project</h2>%s</div></div>"
                 % _spend_table("Project", s["by_project"], usage))
    parts.append("<h2>Spend by developer</h2>%s"
                 % _spend_table("Developer", s["by_developer"], usage, limit=30))
    parts.append("<div class=\"cols\"><div><h2>Spend by service</h2>%s</div>"
                 % _spend_table("Service", s["by_service"], usage))
    parts.append("<div><h2>Spend by model</h2>%s</div></div>"
                 % _spend_table("Model", s["by_model"], usage))
    parts.append("<h2>Spend by CUR usage type (verbatim)</h2>%s"
                 % _spend_table("line_item_usage_type", s["by_usage_type"], usage, limit=30))
    if s["adjustments_by_type"]:
        parts.append("<h2>Credits and other adjustments (not attributed)</h2>%s"
                     % _table(["line_item_line_item_type", "Amount"],
                              [(k, _money(v)) for k, v in s["adjustments_by_type"].items()],
                              numeric=(1,)))

    parts.append("<h2>Attribution coverage</h2>")
    parts.append(_table(
        ["Matched by", "Records", "Spend", "Share of usage"],
        [(k, "{:,}".format(v["records"]), _money(v["cost_usd"]), "%.1f%%" % v["pct_of_usage"])
         for k, v in s["attribution_by_match_method"].items()], numeric=(1, 2, 3)))
    skipped = s.get("ingest", {}).get("cur", {}).get("skipped_product_codes", {})
    if skipped:
        parts.append("<p class=\"sub\">Rows skipped because line_item_product_code is not "
                     "Amazon Bedrock (add codes with --extra-product-code if needed):</p>")
        parts.append(_table(["line_item_product_code", "Rows", "Cost"],
                            [(k, "{:,}".format(v["rows"]), _money(v["cost_usd"]))
                             for k, v in skipped.items()], numeric=(1, 2)))

    cc = s["claude_code"]
    parts.append("<h2>Claude Code usage</h2>")
    parts.append("<p class=\"note\">Billing mode: <b>%s</b>. %s</p>"
                 % (escape(cc["billing_mode"]), escape(cc["note"])))
    if cc["record_count"]:
        parts.append(_table(
            ["Reported cost", "Records", "Input tokens", "Output tokens", "Sessions"],
            [(_money(cc["reported_cost_usd"]), "{:,}".format(cc["record_count"]),
              "{:,}".format(cc["input_tokens"]), "{:,}".format(cc["output_tokens"]),
              "{:,}".format(cc["sessions"]))], numeric=(0, 1, 2, 3, 4)))
        cc_total = cc["reported_cost_usd"]
        parts.append("<div class=\"cols\"><div><h3>By team</h3>%s</div>"
                     % _spend_table("Team", cc["by_team"], cc_total))
        parts.append("<div><h3>By model</h3>%s</div></div>"
                     % _spend_table("Model", cc["by_model"], cc_total))
        parts.append("<h3>By developer</h3>%s"
                     % _spend_table("Developer", cc["by_developer"], cc_total, limit=30))
    else:
        parts.append("<p>No Claude Code usage file was supplied.</p>")

    parts.append(
        "<footer><b>Limitations.</b> CUR data can arrive up to about 24 hours late, so "
        "alerts trail real usage. Shared roles and API keys that are not mapped stay in "
        "\"(unattributed)\". Figures are unblended cost as exported; credits and other "
        "adjustments are shown separately and not allocated to teams. Reconcile against "
        "the invoice before using them for chargeback. Sample code &mdash; evaluate before "
        "use with production accounts.</footer></body></html>")
    return "\n".join(parts)
