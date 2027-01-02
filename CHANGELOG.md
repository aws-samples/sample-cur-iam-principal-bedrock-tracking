# Changelog

All notable changes to this sample are documented here.

## [Unreleased]

### Fixed
- `manual_setup.md`: the TLS-only step now merges into the existing bucket policy instead of replacing it, which removed the statement that lets Data Exports write.

## [2.1.1] - 2027-01-01

### Changed
- HTML report: the "Unattributed spend: what to map" table puts each suggested action on its own full-width row below the principal, and long ARNs wrap instead of squeezing the other columns. Report layout only; no change to calculations or other outputs.

## [2.1.0] - 2027-01-01

Makes reviews trustworthy: a team can explain its spend, trust its budget alerts and resolve missing ownership without rebuilding the analysis each week.

### Added
- Cost basis and coverage: optional CUR columns `line_item_net_unblended_cost`, `line_item_usage_account_id`, `line_item_currency_code` and `billing_period` are read and kept. `--cost-basis unblended|net` chooses the amount used for attribution, budgets and alerts; the report's **Cost basis** table shows unblended and after-discount totals side by side.
- Currency handling: amounts are labelled with the export currency; files with more than one currency are rejected; a missing currency column gives an "assumed USD" warning instead of a silent assumption.
- `--reconcile FILE` with `examples/athena_reconcile_totals.sql`: compares the ingested rows with reference totals by billing period, line item type, account and currency, and lists every difference with what to check.
- `--state-file FILE`: stable `alert_id` on every alert, `new`/`previously_reported` status, Slack posts only for alerts not yet posted, and retractions when a CUR revision means an alert no longer holds.
- Freshness: "data through" (latest usage date) and "report generated" times on the report, in `summary.json` and in Slack; a warning lists teams with no usage rows on the latest data date. `SOURCE_DATE_EPOCH` fixes the generation time for reproducible output.
- `unmapped_principals.csv` and a report table for unattributed spend: principal, account, amount, share and a suggested identity-map key and action (for example, the role ARN behind several sessions).
- FOCUS export: `SubAccountId` and `x_NetUnblendedCost`; `BillingPeriodStart` from `billing_period` and `BillingCurrency` from the export.
- `THREAT_MODEL.md`: T13 (alert state file) and T14 (reference totals file).

### Changed
- `examples/athena_bedrock_export.sql` exports the four optional columns above.
- Budgets are in the export currency and on the chosen cost basis.
- The synthetic demo includes account, currency, after-discount cost and billing period columns and a matching reference totals file; its other figures are unchanged.

## [2.0.0] - 2027-01-01

Extends the Amazon Bedrock cost-attribution sample with developer, team and project attribution and budget guardrails for generative AI workloads on Amazon Bedrock, with optional Claude Code usage detail.

### Added
- `cost_governance/`: local command line toolkit (Python 3.9+, standard library only, no AWS calls).
  - Amazon Bedrock adapter for Amazon Athena CSV exports of CUR 2.0, using the documented column names (`line_item_usage_start_date`, `line_item_usage_type`, `line_item_iam_principal`, `line_item_usage_amount`, `line_item_unblended_cost`, optional `line_item_product_code`). `line_item_usage_type` is kept verbatim; model and token counts are not derived from it.
  - Claude Code adapter for the toolkit's own import CSV (`date, user_id, model, input_tokens, output_tokens, cost_usd`, optional `session_id`). This is not a native Anthropic export format.
  - `--claude-code-billing bedrock|anthropic`. The default, `bedrock`, treats Claude Code cost as already included in the CUR: reported separately, never added to totals, budgets, anomaly detection or the FOCUS export.
  - Identity mapping from IAM principal ARNs (assumed-role sessions, IAM users, IAM roles) and Claude Code user IDs to developer, team and project. Unmatched spend is reported as `(unattributed)` with its share.
  - Attribution summary by team, developer, principal, project, service, model and usage type, plus attribution coverage by match method (`summary.json`, `report.html`).
  - Per-team monthly budget alerts at 50/80/100% with threshold-crossing dates, and daily anomaly alerts (more than 2x the trailing 7-day average and more than $25) written to `alerts.jsonl`. Alerts only; nothing is blocked or throttled.
  - FOCUS-aligned CSV export (`focus_export.csv`).
  - Optional Slack incoming-webhook notification, sent only when `--slack-webhook` is passed explicitly; `--notify-since` limits posts to new alerts on scheduled runs.
  - Spend by week (Monday start) per team and developer, and a linear month-end projection with forecast warnings for the latest incomplete month.
  - Credits, refunds and taxes (`line_item_line_item_type`) reported separately from usage; skipped product codes listed with cost; `--extra-product-code` to keep more codes.
  - One-command synthetic demo: `python3 -m cost_governance demo`.
- `tests/`: unit and end-to-end tests with synthetic fixtures.
- `examples/`: Amazon Athena export query, identity map, budgets and Claude Code import examples.
- `.github/workflows/ci.yml`: runs the tests and the demo on Python 3.9 and 3.12.

### Fixed before release (pre-publication review)
- Slack webhook URLs with whitespace or control characters are rejected, and no request failure can print the URL.
- Credits without a principal no longer push unattributed spend negative or attributed spend above 100%.
- Gaps in the input are no longer treated as zero spend by anomaly detection.
- IAM role ARNs copied from the console (with paths) now match assumed-role sessions; account-specific keys no longer match other accounts; bare names no longer collide across principal kinds.
- Non-UTF-8 files, malformed CSV, `NaN`/infinite costs and dates with trailing text now fail with a clear error instead of a traceback or invalid JSON; budgets JSON accepts a byte-order mark.
- A month that lands exactly on 100% of budget now raises the 100% alert despite floating-point rounding.
- Corrected the Data Exports path in `manual_setup.md` and `agent.md`: AWS adds the export name, so files land under `curdata/curexport/curexport/data/`. Tables created from the v1 instructions return 0 rows; update `LOCATION` and `storage.location.template`.
- The v1 example queries labelled the `line_item_usage_amount` sum `total_tokens`; it is now `total_usage_amount`, because the unit depends on the usage type (for example, thousands of tokens).
- Bidirectional-override and control characters in input values are replaced in the HTML report, CSV export and Slack text so names cannot display as something else.
- Identity-map rows without a team are rejected instead of silently ignored, and budget keys that differ from a team name only by case produce a warning.

### Changed
- `README.md`: v2 section covering problem, architecture, setup, input formats, outputs and limitations.
- `THREAT_MODEL.md`: threats T6–T12 and controls for the new code.
- `SECURITY_SCAN_RESULTS.md`: records the v2 Slingshot scan (commit `2d41817`, 2027-01-01, approved with no high-severity findings); v1 results kept as history.
- `agent.md`: optional Phase 5 for running the toolkit on query results.
- `.gitignore`: Python caches and toolkit output folders.

## [1.0.0] - 2026-06-05

Initial aws-samples publication (documentation only): agent-driven and manual setup for querying CUR 2.0 IAM principal data with Amazon Athena using partition projection, plus the threat model and security guidance.
