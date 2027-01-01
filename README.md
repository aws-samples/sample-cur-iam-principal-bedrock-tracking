# Analyzing Granular Cost Attribution for Amazon Bedrock via Amazon Athena

Demonstrates how to query Cost and Usage Report data exported from AWS Billing and Cost Management with Amazon Athena to attribute Amazon Bedrock costs to individual AWS Identity and Access Management (IAM) principals.

Answers questions like:
- Which IAM user/role is driving our Amazon Bedrock bill?
- How much did principal X spend on Amazon Bedrock last month?

**New in v2:** a local cost governance toolkit that turns the output of [`examples/athena_bedrock_export.sql`](./examples/athena_bedrock_export.sql) into per-developer, per-team and per-project attribution for any generative AI workload on Amazon Bedrock, optionally adds per-tool usage detail (such as Claude Code), and raises monthly budget and anomaly alerts. See [v2: Cost governance toolkit](#v2-generative-ai-cost-governance-toolkit-attribution-and-budget-alerts).

---

## Architecture

```
┌────────────────────┐       ┌──────────────────────┐       ┌─────────────────┐
│  Data Export       │       │  Amazon Simple       │       │  AWS Glue       │
│  (Standard Export) │──────▶│  Storage Service     │◀─────▶│  Data Catalog   │
│                    │       │  (Amazon S3)         │       │  (cur_database) │
└────────────────────┘       │  data/BILLING_PERIOD= │       └────────┬────────┘
                             └──────────────────────┘                │
                                        │                            │
                                        ▼                            ▼
                             ┌──────────────────────┐       ┌─────────────────┐
                             │   Amazon Athena       │       │  Partition      │
                             │   (Query Engine)      │◀──────│  Projection     │
                             │                      │       │  (auto-discover)│
                             └──────────┬───────────┘       └─────────────────┘
                                        │
                                        ▼
                             ┌──────────────────────┐
                             │   Query Results       │
                             │   (Cost by IAM        │
                             │    Principal)         │
                             └──────────────────────┘
```

**Data flow:** The Data Export from AWS Billing and Cost Management delivers Cost and Usage Report data as Parquet files (with IAM principal tracking enabled) to Amazon S3 in Hive-style partitions. An AWS Glue table with partition projection makes each billing period queryable in Amazon Athena automatically — no crawlers or scheduled jobs needed.

---

## Quick Start

This repo is driven by an AI coding agent. `agent.md` walks it through checking prereqs, setting up missing pieces, and running the query.

1. Clone the repo.
2. Launch Claude Code (`claude`) or Kiro CLI (`kiro`) in this directory.
3. Prompt:
   > Read agent.md and follow its workflow to set up Cost and Usage Report tracking and run the Amazon Bedrock-by-principal query for the current month.

Prefer doing it by hand? See [`manual_setup.md`](./manual_setup.md).

---

## Prerequisites

- AWS Command Line Interface (AWS CLI) authenticated with permissions for AWS Glue, Amazon S3, and Amazon Athena (see [Required IAM Permissions](#required-iam-permissions) below)
- Cost and Usage Report data in `us-east-1`
- For the optional v2 toolkit: Python 3.9 or later (no extra packages)

---

## Required IAM Permissions

The following least-privilege IAM policy grants the permissions needed to run this sample:

```json
{
  "Version": "2012-10-17",
  "Statement": [
    {
      "Sid": "GlueAccess",
      "Effect": "Allow",
      "Action": [
        "glue:CreateDatabase",
        "glue:GetDatabase",
        "glue:CreateTable",
        "glue:GetTable"
      ],
      "Resource": [
        "arn:aws:glue:us-east-1:ACCOUNT_ID:catalog",
        "arn:aws:glue:us-east-1:ACCOUNT_ID:database/cur_database",
        "arn:aws:glue:us-east-1:ACCOUNT_ID:table/cur_database/curexport"
      ]
    },
    {
      "Sid": "AthenaAccess",
      "Effect": "Allow",
      "Action": [
        "athena:StartQueryExecution",
        "athena:GetQueryExecution",
        "athena:GetQueryResults"
      ],
      "Resource": "arn:aws:athena:us-east-1:ACCOUNT_ID:workgroup/primary"
    },
    {
      "Sid": "S3ReadBillingData",
      "Effect": "Allow",
      "Action": [
        "s3:GetObject",
        "s3:ListBucket"
      ],
      "Resource": [
        "arn:aws:s3:::CUR_BUCKET",
        "arn:aws:s3:::CUR_BUCKET/*"
      ]
    },
    {
      "Sid": "S3WriteAthenaResults",
      "Effect": "Allow",
      "Action": "s3:PutObject",
      "Resource": "arn:aws:s3:::CUR_BUCKET/athena-results/*"
    }
  ]
}
```

Replace `ACCOUNT_ID` and `CUR_BUCKET` with your values. If you use a workgroup other than `primary`, update the Amazon Athena resource ARN accordingly.

---

## Security

This sample processes sensitive billing data including IAM principal identifiers and account information. Before deploying, implement the security controls below. For detailed commands, see the [Security Considerations](./manual_setup.md#security-considerations) section in `manual_setup.md`.

**AWS responsibilities (security of the cloud):** AWS secures the underlying infrastructure for Amazon S3, Amazon Athena, AWS Glue, and AWS Billing and Cost Management.

**Customer responsibilities (security in the cloud):**

Enable Amazon S3 default encryption:
```bash
aws s3api put-bucket-encryption --bucket $CUR_BUCKET \
  --server-side-encryption-configuration \
  '{"Rules":[{"ApplyServerSideEncryptionByDefault":{"SSEAlgorithm":"AES256"},"BucketKeyEnabled":true}]}' \
  --region $CUR_REGION
```

Enable Amazon S3 Block Public Access:
```bash
aws s3api put-public-access-block --bucket $CUR_BUCKET \
  --public-access-block-configuration \
  BlockPublicAcls=true,IgnorePublicAcls=true,BlockPublicPolicy=true,RestrictPublicBuckets=true \
  --region $CUR_REGION
```

Enable AWS CloudTrail data event logging for the bucket:
```bash
aws cloudtrail put-event-selectors --trail-name <your-trail-name> \
  --event-selectors '[{"ReadWriteType":"All","IncludeManagementEvents":true,"DataResources":[{"Type":"AWS::S3::Object","Values":["arn:aws:s3:::CUR_BUCKET/"]}]}]' \
  --region $CUR_REGION
```

Additional controls documented in [`manual_setup.md`](./manual_setup.md#security-considerations):
- Enforce TLS-only access via bucket policy
- Encrypt Amazon Athena query results in workgroup settings
- Enable AWS Glue Data Catalog encryption
- Configure key management for AWS Key Management Service (AWS KMS) keys

For more information, see the [AWS Shared Responsibility Model](https://aws.amazon.com/compliance/shared-responsibility-model/).

---

## v2: Generative AI cost governance toolkit (attribution and budget alerts)

### Problem

Engineering and finance leaders rolling out generative AI on Amazon Bedrock (AI coding assistants such as Claude Code, agents, chat applications and batch pipelines) need to answer "which developer, team or project spent what this week, and are we about to exceed the budget?" Spend arrives as an account-level total, split across IAM roles, shared keys and seats, and usually gets explained only after an overrun. The query above attributes Amazon Bedrock cost in the AWS Cost and Usage Report (CUR) to IAM principals. The toolkit reads a per-day export of the same data (from [`examples/athena_bedrock_export.sql`](./examples/athena_bedrock_export.sql), which adds the date, line item type, account, currency and after-discount cost columns the toolkit uses) and takes it the rest of the way to teams, projects and alerts. This covers the Amazon Bedrock spend included in your export, whichever model or application generated it (see **Product codes** under Limitations).

### Architecture

```
 Amazon Athena query          Claude Code usage CSV        identity_map.csv   budgets.json
 (examples/athena_bedrock_    (toolkit import format,      principal -> team  {team: per month}
  export.sql) -> CSV           optional)                        │                  │
        │                           │                           │                  │
        ▼                           ▼                           │                  │
 ┌──────────────┐           ┌──────────────┐                    │                  │
 │ CUR adapter  │           │ Claude Code  │                    │                  │
 │ (billed $)   │           │ adapter      │                    │                  │
 └──────┬───────┘           └──────┬───────┘                    │                  │
        └──────────┬───────────────┘                            │                  │
                   ▼                                            │                  │
          canonical records ◀──── identity mapping ◀────────────┘                  │
                   │              (ARN, role session, IAM user, role)              │
                   ▼                                                               │
   attribution summary ── guardrails (50/80/100% monthly budget, daily anomaly) ◀──┘
                   │
                   ▼
   summary.json · report.html · alerts.jsonl · focus_export.csv · unmapped_principals.csv
   (optional) reconciliation against reference totals · alert state between runs · Slack
```

FOCUS is the FinOps Open Cost and Usage Specification.

The toolkit is a local command line tool (Python 3.9+, standard library only). It reads files you give it, writes files to an output folder, and makes **no AWS API calls**. It **never blocks or throttles workloads**: it produces reports and alerts only. Its one network call is an optional Slack incoming webhook, made only when you pass `--slack-webhook`.

### Setup (about 30 minutes once CUR data is delivering)

The timings below assume a CUR 2.0 data export that includes IAM principal data, with **Hourly** or **Daily** time granularity, is already delivering to Amazon S3 and is queryable in Amazon Athena. Budget crossing dates and anomaly alerts need daily spend, which a monthly-granularity export can't provide. If you don't have an export yet, create one first ([`manual_setup.md`](./manual_setup.md), Step 0) and allow up to 24 hours for the first delivery.

1. **Try the synthetic demo (1 minute).** From the repo root:
   ```bash
   python3 -m cost_governance demo
   open demo-output/report.html   # macOS; use xdg-open on Linux
   ```
   The demo generates **synthetic data** (3 teams, 25 principals, 60 days, a seeded budget breach and spend anomaly, and an unmapped shared role) and labels it `SYNTHETIC DEMO DATA` in `summary.json`, `alerts.jsonl` and `report.html`. The generated inputs are written to `demo-output/demo-data/` so you can inspect them.
2. **Export Amazon Bedrock rows (10 minutes).** Complete the setup at the top of this README (Phases 1–3 in [`agent.md`](./agent.md), or [`manual_setup.md`](./manual_setup.md)) so that `cur_database.curexport` exists. Edit the billing periods in [`examples/athena_bedrock_export.sql`](./examples/athena_bedrock_export.sql), run it in Amazon Athena and download the result CSV (Athena names it `<query-id>.csv`; rename it, for example to `bedrock_export.csv`). Use this query, not the per-principal query above: the toolkit needs its per-day date column. Optionally, also run [`examples/athena_reconcile_totals.sql`](./examples/athena_reconcile_totals.sql) with the same billing periods and download it as `reference_totals.csv` (see [Reconciliation](#reconciliation)).
   Keep the export, identity map and budgets **outside this repository** (for example in `~/cost-governance-inputs/`): they contain IAM principals and developer identities, and only the output folders are git-ignored.
3. **Write an identity map (10 minutes).** Copy [`examples/identity_map.csv`](./examples/identity_map.csv) and add one row per developer, CI user or team role (see [Identity map](#identity-map)).
4. **Set budgets (2 minutes).** Copy [`examples/budgets.json`](./examples/budgets.json) and set a monthly budget per team, in the currency of your export.
5. **Run the report (1 minute).**
   ```bash
   python3 -m cost_governance report \
     --cur ~/cost-governance-inputs/bedrock_export.csv \
     --identity-map ~/cost-governance-inputs/identity_map.csv \
     --budgets ~/cost-governance-inputs/budgets.json \
     --reconcile ~/cost-governance-inputs/reference_totals.csv \
     --out output
   ```
   `--reconcile` is optional. Add `--claude-code claude_code_usage.csv` to include Claude Code usage (see below).
6. **Map unattributed spend (5 minutes).** Open `output/unmapped_principals.csv`. Each row is an identity-map key suggested for spend that matched no key (for example, the role ARN behind several sessions), with the amount, the principals it covers and a suggested action. Fill in `team` (and `project`), then copy the first four columns (`principal_id,team,project,developer`) into your identity map and rerun. Copy only those four columns: a row with more fields than the identity map's header is rejected. If you don't have an identity map yet, you can pass the completed file itself as `--identity-map`, because columns named in the header but not used are ignored. Rows without a principal can't be mapped and are not listed; they stay in the report's unattributed table.

The command prints totals, warnings and alerts, and exits with `0` on success, `2` on a usage or input error (the message names the file and line), or `3` if the optional Slack post fails or the state file can't be updated after posting (all output files are still written).

Run the tests with `python3 -m unittest discover -s tests -t .`

### Input formats

**Amazon Bedrock (CUR 2.0 via Amazon Athena CSV).** Required columns, named exactly as in the CUR 2.0 table: `line_item_usage_start_date`, `line_item_usage_type`, `line_item_iam_principal`, `line_item_usage_amount`, `line_item_unblended_cost`. Optional:

- `line_item_product_code`: when present, rows other than `AmazonBedrock` / `AmazonBedrockService` are skipped, and each skipped code is listed in `summary.json` and the report with its row count and cost. Use `--extra-product-code CODE` (repeatable) to keep additional codes.
- `line_item_line_item_type`: when present, rows whose type ends in `Usage` (`Usage`, `DiscountedUsage`, `SavingsPlanCoveredUsage`) are usage; everything else (`Credit`, `Refund`, `Tax`, `Fee`, discounts) is reported as **credits and adjustments**. Adjustments count toward the net billed total and the FOCUS export, but not toward attribution percentages, budgets or anomalies. Without this column, rows with a positive or zero cost are treated as usage and rows with a negative cost are treated as adjustments (type `NEGATIVE_UNTYPED`), with a warning. Export this column so credits, refunds and taxes are classified correctly.
- `line_item_net_unblended_cost`: cost after discounts. Shown beside the unblended total, and required for `--cost-basis net`. If any kept row has an empty value, the after-discount total is not shown or reconciled (with a warning), and `--cost-basis net` is refused.
- `line_item_usage_account_id`: shown in the unattributed table, exported as `SubAccountId`, and compared by `--reconcile`.
- `line_item_currency_code`: the currency of every amount. A file with more than one currency is rejected, because amounts in different currencies can't be added. Without this column the toolkit assumes USD and says so in a warning.
- `billing_period`: the CUR billing period (`YYYY-MM`). Required for `--reconcile`, and used for `BillingPeriodStart`; without it, the month of the usage date is used there, which can differ for credits and refunds.

**Cost basis (`--cost-basis`).** `unblended` (default) uses `line_item_unblended_cost` for attribution, budgets and alerts; `net` uses `line_item_net_unblended_cost` (after discounts such as Savings Plans or negotiated rates, where they apply). Both totals are shown in the report's **Cost basis** table whenever both columns are exported, so the difference is visible. Set budgets on the same basis you report on. The FOCUS export's `BilledCost` is always the unblended cost.

Values are parsed strictly: costs must be finite numbers (blank, `NaN` and `inf` are rejected); dates must be `YYYY-MM-DD`, optionally followed by a time; a blank `line_item_usage_amount` counts as 0. Files must be UTF-8 (a byte-order mark is fine). Any error stops the run with the file and line number. The CUR is the source of truth for dollars. `line_item_usage_type` is kept verbatim as a reporting dimension; the toolkit does **not** derive model names or input/output tokens from it.

**Optional tool usage detail: Claude Code (toolkit import format).** The CUR attributes spend to IAM principals but doesn't carry the model and token figures a tool reports. This optional import adds cost by developer, team and model, total input and output tokens, and a session count; in this release it is exposed as `--claude-code`. This is the toolkit's own CSV contract, **not** a native Anthropic export. Produce it from your Claude Code telemetry or usage report:

| Column | Required | Notes |
|---|---|---|
| `date` | yes | `YYYY-MM-DD` |
| `user_id` | yes | The identity you map in the identity map (for example, the developer's email) |
| `model` | yes | As reported by your source |
| `input_tokens`, `output_tokens` | yes | Numbers, rounded to whole tokens (blank counts as 0) |
| `cost_usd` | yes | Cost in USD as reported by your source; must be a finite number |
| `session_id` | no | Used to count sessions |

**Claude Code billing mode (`--claude-code-billing`), which prevents double counting:**

- `bedrock` (default): Claude Code runs through Amazon Bedrock, so its spend is already in the CUR under the developer's IAM principal. Claude Code cost is shown in its own report section (cost by developer, team and model, total tokens, session count) and is **never** added to totals, budgets, anomaly detection or the FOCUS export.
- `anthropic`: Claude Code is billed outside AWS (for example, direct API billing) and you declare the two sources disjoint. Only in this mode is Claude Code cost added to totals, and the report states that the sources were declared disjoint. `cost_usd` should then be the amount you are actually billed, from your provider's billing or usage report; cost estimated from telemetry may differ, and the toolkit does not allocate subscription or seat fees or reconcile against an invoice.

<a id="reconciliation"></a>**Reference totals CSV (`--reconcile`).** The output of [`examples/athena_reconcile_totals.sql`](./examples/athena_reconcile_totals.sql): `billing_period`, `line_item_line_item_type`, `unblended_cost`, and optionally `line_item_usage_account_id`, `line_item_currency_code`, `net_unblended_cost`. The toolkit sums the CUR rows it ingested by the same keys and lists each key as `match`, `amount_differs`, `missing_from_export` or `missing_from_reference`, with what to check. A dimension is compared only when both files have it; the report lists dimensions that were not compared. This checks that the export reached the toolkit complete and unchanged (same filters, no truncated or edited file, no CUR update between the two queries). It does not reconcile against your invoice.

<a id="identity-map"></a>**Identity map CSV.** Columns `principal_id,team,project` plus optional `developer`. Every row needs a `team`. Rows with a blank `principal_id` are ignored, and duplicate keys are rejected (including the same role ARN written with and without its path). Keys are matched case-insensitively, most specific first:

| Key in `principal_id` | Matches | Example |
|---|---|---|
| Full principal string | Exactly that ARN or user ID (also federated-user and root ARNs, which only match this way) | `arn:aws:sts::111122223333:federated-user/build` |
| Role session name | `arn:aws:sts::<acct>:assumed-role/<Role>/<session>`; typically the SSO user name or email | `alice@example.com` |
| IAM user ARN, or `user/<name>` | IAM user ARNs. The full ARN is account-specific and may include a path; `user/<name>` matches that user name in any account | `arn:aws:iam::111122223333:user/ci-product` |
| IAM role ARN, or `role/<RoleName>` | IAM role and assumed-role ARNs (team-level; the developer is the session name). Paste the role ARN from the IAM console, path included; it matches only that account. `role/<RoleName>` matches that role name in any account | `arn:aws:iam::111122223333:role/service-role/DocPipelineBatchRole` |

Bare names (no `user/` or `role/` prefix) only match exact strings and role session names, so a key meant for one kind of principal can't capture another with the same name. If several accounts reuse a role name, use the account-specific role ARN.

Spend that matches no key (shared roles, shared API keys, empty principals) is reported as **`(unattributed)`**, with its dollar amount and percentage, rather than spread across teams.

**Budgets JSON.** `{"team": monthly_budget}`, in the currency of the export and on the chosen cost basis. Budgets are evaluated per calendar month. Budget keys must match team names in the identity map exactly, including case; the run warns when a key differs from a team only by case, and `summary.json` lists teams with spend but no budget under `teams_without_budget`.

### Outputs

| File | Contents |
|---|---|
| `summary.json` | Currency, cost basis and both unblended and after-discount totals; **data through** date (latest usage date) and report generation time, with the latest date per team; reconciliation result; net billed total, usage, credits and adjustments by type; attributed and unattributed amounts and % (of usage); spend by team, developer, principal, project, service, model and verbatim usage type; **spend by week** (Monday start, partial weeks flagged) per team and developer; attribution by match method; skipped product codes; data gaps; unattributed principals with suggested mapping; retracted alerts (with `--state-file`); warnings; Claude Code section; budget status with month-end projection; alerts |
| `alerts.jsonl` | One JSON alert per line, each with an `alert_date` and a stable `alert_id` (for example `budget:platform:2026-11:80`), plus `status` (`new` or `previously_reported`) with `--state-file`: budget alerts at 50% (info), 80% (warning) and 100% (critical) of each team's monthly budget, dated when the threshold was crossed; **forecast** warnings when the latest month's linear run-rate projects past 100% before the budget is actually reached; anomaly alerts when a team's daily spend exceeds 2x its trailing 7-day average and 25 in the export currency ($25 for USD) |
| `report.html` | Self-contained HTML report (no scripts, no external resources), headed with the data-through date and generation time |
| `unmapped_principals.csv` | Identity-map rows to complete for unattributed spend: `principal_id` (the suggested key), empty `team`, `project`, `developer`, then the principals it covers, account, amount, currency and a suggested action. Copy the first four columns into your identity map once `team` is filled in |
| `focus_export.csv` | FOCUS-aligned subset: `BillingPeriodStart, ProviderName, ServiceName, ResourceId, Tags, BilledCost, BillingCurrency, UsageQuantity, UsageUnit, SubAccountId`, plus `x_UsageType`, `x_LineItemType` and `x_NetUnblendedCost`. Billed records only, including credits, so the file sums to the net billed total. Numbers are plain decimals |

Amount fields in `summary.json` and `alerts.jsonl` keep their v2.0 names ending in `_usd` for compatibility; they are in the currency given by `currency` in `summary.json`.

Optional: `--slack-webhook https://hooks.slack.com/services/...` posts one summary message of the alerts. Only `https://hooks.slack.com/services/` (or `/triggers/`, `/workflows/`) URLs with no spaces or embedded credentials are accepted, and the URL is never printed, even in errors. Treat it as a secret: it may be stored in your shell history. Post only to a restricted channel, because the message names teams and their spend. Nothing is posted when there are no alerts.

**Scheduled runs.** For a daily run (for example, from cron), re-export the current and previous billing periods every day, because the CUR revises recent days, and pass a state file kept between runs:

```bash
python3 -m cost_governance report --cur bedrock_export.csv --identity-map identity_map.csv \
  --budgets budgets.json --reconcile reference_totals.csv \
  --state-file output/alert_state.json --slack-webhook "$SLACK_WEBHOOK_URL" --out output
```

With `--state-file`, each alert is marked `new` or `previously_reported`, and Slack receives only alerts it hasn't received yet. An alert that no longer holds after a CUR revision (for example, a day's spend was revised below the anomaly threshold) is listed as **retracted** in the report and posted once as a retraction. Alerts are only retracted when the current export could have produced them again, so an alert outside the export window is left alone. Forecast warnings are posted once per team and month and are never retracted, because the run-rate projection moves with every day of data. An alert is marked as posted only after Slack accepts the message, so a failed post is retried on the next run. The state file is plain JSON with team names, dates and alert messages; keep it with the reports, and delete it to start over. Without a webhook, the file still tracks which alerts are new in the report.

Without a state file, you can instead add `--notify-since YYYY-MM-DD` so Slack only receives alerts dated on or after that day instead of every alert in the month again. The filter uses each alert's `alert_date`, which is a **data** date (the day a threshold was crossed, or the last day of data for forecasts), not the run date. The date is inclusive. Because CUR data arrives late, set it a few days before the previous run's data end date (`period.end` in `summary.json`), not to today; overlapping windows mean an alert may be posted twice, but none is skipped. `alerts.jsonl` always contains every alert.

### Limitations

- **CUR lag.** CUR data is typically updated within about 24 hours and can be revised until the billing period is finalized, so alerts trail real usage and figures for recent days can change. These are guardrails, not real-time enforcement.
- **Shared keys and roles land in unattributed.** Attribution is only as good as the identity data. A shared role or API key without a per-developer session name can be mapped to a team at best, and stays `(unattributed)` if not mapped.
- **Reconcile against the invoice for chargeback.** Figures are cost as exported, on the chosen basis (`line_item_unblended_cost` by default, or `line_item_net_unblended_cost` with `--cost-basis net`). The billed total is usage plus exported adjustments. `--reconcile` checks the export against reference totals from the same CUR table, not against the invoice. Credits, refunds, taxes and discounts are reported separately and not allocated to teams; amortized commitments are not modelled. Reconcile with your invoice before using the figures for chargeback.
- **No model or token breakdown from the CUR.** By design, until a documented usage-type mapping exists. Model and token figures come only from the Claude Code file. `line_item_usage_amount` is passed through as exported; in a December 2026 check against a real CUR 2.0 export, token usage types reported it in thousands of tokens, so `UsageUnit` is left empty for CUR rows rather than guessed.
- **Claude Code billing mode is your declaration.** The toolkit cannot detect whether the sources overlap; choose `bedrock` unless you know Claude Code is billed outside AWS.
- **Anomaly baseline.** A day is evaluated only when the export has usage rows (for any team) on that day and on each of the 7 days before it. So the first 7 days, and the 7 days after any whole-day gap, are not evaluated; gaps are listed in the report. This detects whole-day gaps but cannot establish completeness for individual teams: on days that are present, a team with no rows counts as $0. The run warns, and the report notes, when a team has no usage rows on the latest data date (this can be real inactivity or missing data); `summary.json` lists the latest usage date for every team.
- **Forecast is a linear run-rate.** Projected month-end spend extrapolates the latest month's spend so far evenly across the month; it does not model seasonality or planned work.
- **Product codes.** The default filter keeps `AmazonBedrock` and `AmazonBedrockService`. If some of your Amazon Bedrock-related spend appears under another product code, it is skipped; check the skipped-codes table and the optional query at the end of `examples/athena_bedrock_export.sql`.
- **Input size.** Records are held in memory. On a laptop, 500,000 rows (5,000 developers, 50 teams) took about 15 seconds and 250 MB of memory, measured on synthetic data. Keep the per-day aggregation in the example query; for very large organizations, run per billing period or per payer account.
- **Static identity map.** Each principal maps to one team and project for the whole imported period. If people change teams, run the periods separately with the matching map.
- **FOCUS export is a subset.** `focus_export.csv` contains a subset of FOCUS columns plus two `x_` columns; it is not a complete FOCUS dataset, so check the columns against the tool you load it into.
- **Outputs contain identities.** Reports include IAM principal ARNs and developer identifiers (for example, emails). Store and share them with the same care as the CUR data.
- **Example queries not run in this repo's tests.** `examples/athena_bedrock_export.sql` and `examples/athena_reconcile_totals.sql` follow the table definition in `manual_setup.md`. In January 2027 both were run unchanged (apart from the billing periods) against a real CUR 2.0 export in one test account, and the export reconciled exactly with the reference totals; removing one row from the export was reported as a difference. That account's Amazon Bedrock spend was small (under $1, all usage, one currency), so credits, multiple accounts and multiple currencies were exercised only with synthetic data. In that export, `line_item_net_unblended_cost` was empty on every Amazon Bedrock row, so check yours before relying on `--cost-basis net`. The automated tests use synthetic CSVs with the same column names.

---

## Files

| File | Purpose |
|---|---|
| [`agent.md`](./agent.md) | Steering prompt for Claude Code / Kiro CLI |
| [`manual_setup.md`](./manual_setup.md) | Manual step-by-step setup |
| [`THREAT_MODEL.md`](./THREAT_MODEL.md) | Security threat analysis (STRIDE) |
| [`SECURITY_SCAN_RESULTS.md`](./SECURITY_SCAN_RESULTS.md) | Security scan record |
| [`cost_governance/`](./cost_governance/) | v2 toolkit (Python 3.9+, standard library only) |
| [`tests/`](./tests/) | Unit and end-to-end tests (synthetic fixtures) |
| [`examples/`](./examples/) | Amazon Athena export and reconciliation queries, identity map, budgets and Claude Code import examples |
| [`CHANGELOG.md`](./CHANGELOG.md) | Version history |

---

## Note for existing users

If you previously set up Cost and Usage Report tracking with an AWS Glue crawler, AWS Lambda triggers, or an Amazon EventBridge schedule — **you don't need any of that**. This approach uses Amazon Athena partition projection, so new billing periods are queryable the moment AWS Billing and Cost Management delivers files, with zero ongoing infrastructure.

---

## Important

This is sample code for educational purposes only. You should work with your security and legal teams to meet your organizational security, regulatory, and compliance requirements before deployment.

## Security Issue Notifications

See [CONTRIBUTING](CONTRIBUTING.md#security-issue-notifications) for more information.

## License

This library is licensed under the MIT-0 License. See the LICENSE file.
