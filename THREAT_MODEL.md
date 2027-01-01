# Threat Model

Security analysis for the Cost and Usage Report Amazon Bedrock tracking sample.

## Data Flow Diagram

```
┌─────────────────────────────────────────────────────────────────────────────┐
│                          AWS Account (Trust Boundary)                        │
│                                                                             │
│  ┌──────────────┐      ┌──────────────┐      ┌──────────────────────────┐  │
│  │ AWS Billing  │      │ Amazon Simple│      │       AWS Glue           │  │
│  │ & Cost Mgmt  │─────▶│ Storage Svc  │◀────▶│  (Data Catalog metadata) │  │
│  │ (Data Export)│      │ (Amazon S3)  │      │                          │  │
│  └──────────────┘      └──────┬───────┘      └────────────┬─────────────┘  │
│                               │                            │                │
│                               ▼                            ▼                │
│                        ┌──────────────┐                                     │
│                        │Amazon Athena │                                     │
│                        │(Query Engine)│                                     │
│                        └──────┬───────┘                                     │
│                               │                                             │
│                               ▼                                             │
│                        ┌──────────────┐                                     │
│                        │ Query Results│                                     │
│                        │ (S3 output)  │                                     │
│                        └──────────────┘                                     │
│                               │                                             │
└───────────────────────────────┼─────────────────────────────────────────────┘
                                │
                                ▼
                    ┌────────────────────┐
                    │   User / Analyst   │
                    │ (IAM Principal)    │
                    └────────────────────┘
```

**Trust boundaries:**
- AWS account boundary (all resources reside within a single account)
- AWS Identity and Access Management (IAM) authentication boundary (all access requires valid AWS credentials)
- Network boundary (all API calls over HTTPS/TLS)

---

## Assets

| Asset | Sensitivity | Description |
|-------|-------------|-------------|
| Cost and Usage Report data | HIGH | Contains billing amounts, account IDs, IAM principal ARNs, usage patterns |
| IAM principal identifiers | HIGH | Reveals who is using which services and how much they spend |
| AWS Glue Data Catalog metadata | MEDIUM | Table schemas and Amazon Simple Storage Service (Amazon S3) locations |
| Amazon Athena query results | HIGH | Aggregated cost data by principal |
| Amazon Athena query history | MEDIUM | Reveals what queries analysts run |
| v2 toolkit input files (CUR CSV export, Claude Code usage CSV, identity map) | HIGH | Local copies of billing data, IAM principal ARNs, developer identifiers (for example, emails) and team structure |
| v2 toolkit outputs (`summary.json`, `report.html`, `alerts.jsonl`, `focus_export.csv`) | HIGH | Per-developer and per-team spend; same sensitivity as Amazon Athena query results |
| Slack incoming webhook URL (optional) | HIGH | Bearer-style secret: anyone holding it can post to the channel |

---

## Threat Analysis (STRIDE)

### T1: Unauthorized access to billing data

| | |
|---|---|
| **Category** | Information Disclosure |
| **Threat** | An unauthorized user or overly permissive IAM role gains read access to the Amazon S3 bucket containing Cost and Usage Report data |
| **Impact** | Exposure of billing amounts, IAM principal ARNs, account structure, and usage patterns |
| **Likelihood** | Medium — common misconfiguration if bucket policies are not scoped |
| **Mitigation** | (1) Enable Amazon S3 Block Public Access. (2) Apply least-privilege bucket policies restricting access to specific IAM principals. (3) Enable AWS CloudTrail logging for Amazon S3 data events. (4) Use IAM policy conditions to restrict access by source IP or VPC endpoint |
| **Residual risk** | Low after mitigations applied |

### T2: IAM principal information exposure via query results

| | |
|---|---|
| **Category** | Information Disclosure |
| **Threat** | Amazon Athena query results stored in Amazon S3 expose IAM principal ARNs and cost data to users who should not have access |
| **Impact** | Unauthorized visibility into who is using Amazon Bedrock and at what cost |
| **Likelihood** | Medium — query results are written to a shared bucket prefix |
| **Mitigation** | (1) Encrypt Amazon Athena query results (SSE-S3 or SSE-KMS via AWS Key Management Service). (2) Use separate Amazon S3 prefixes or buckets for query results with restrictive policies. (3) Configure Amazon Athena workgroup-level access controls. (4) Set query result retention/lifecycle policies |
| **Residual risk** | Low after mitigations applied |

### T3: Cost data tampering

| | |
|---|---|
| **Category** | Tampering |
| **Threat** | A compromised IAM principal modifies or deletes Cost and Usage Report data in Amazon S3, causing inaccurate cost attribution |
| **Impact** | Incorrect billing attribution, inability to audit spend, potential financial impact |
| **Likelihood** | Low — requires write access to the bucket |
| **Mitigation** | (1) Enable Amazon S3 versioning on the Cost and Usage Report bucket. (2) Apply bucket policies denying `s3:DeleteObject` and `s3:PutObject` to non-service principals on the data prefix. (3) Enable AWS CloudTrail logging. (4) Use the "Overwrite existing data export file" versioning option to detect unexpected changes |
| **Residual risk** | Low after mitigations applied |

### T4: Overly permissive IAM roles for AWS Glue and Amazon Athena

| | |
|---|---|
| **Category** | Elevation of Privilege |
| **Threat** | Users granted broad AWS Glue or Amazon Athena permissions can modify the table definition to point to arbitrary Amazon S3 locations, potentially accessing data outside their scope |
| **Impact** | Unauthorized data access; AWS Glue table could be redirected to exfiltrate data |
| **Likelihood** | Low — requires `glue:UpdateTable` permissions |
| **Mitigation** | (1) Use the least-privilege IAM policy provided in README.md (read-only AWS Glue access for query users). (2) Separate "admin" (table creation) from "analyst" (query-only) IAM roles. (3) Use AWS Lake Formation for fine-grained access control if multiple teams share the catalog |
| **Residual risk** | Low after mitigations applied |

### T5: Denial of service via excessive Amazon Athena queries

| | |
|---|---|
| **Category** | Denial of Service |
| **Threat** | A user or automated process runs excessive queries, consuming Amazon Athena resources and incurring unexpected costs |
| **Impact** | Elevated AWS costs; potential throttling affecting other users |
| **Likelihood** | Low — Amazon Athena scales automatically and has per-account limits |
| **Mitigation** | (1) Set Amazon Athena workgroup query data scan limits. (2) Use AWS Budgets alerts for Amazon Athena spend. (3) Monitor query frequency via AWS CloudTrail |
| **Residual risk** | Low — bounded by AWS service limits |

---

## v2 Cost Governance Toolkit (`cost_governance/`)

v2 adds executable Python code. It runs locally on the analyst's workstation or a CI runner, reads files supplied by the user, and writes files to an output directory.

**Data flow:**

```
CUR CSV export ─┐
Claude Code CSV ─┼─▶ cost_governance (local process) ─▶ output/ (JSON, HTML, CSV, JSON lines)
identity map ───┤                                    ├─▶ Slack incoming webhook (only if --slack-webhook is passed)
budgets JSON ───┤                                    └─▶ alert state JSON (only if --state-file is passed; read and rewritten)
reference totals ┤ (optional, --reconcile)
alert state JSON ┘ (optional, --state-file)
```

**Properties relevant to security:**

- No AWS API calls and no AWS credentials needed. Producing the CUR export (Amazon Athena) stays covered by T1–T5 and the least-privilege policy in README.md.
- No shell execution, no `eval`/`exec`, no dynamic imports, no deserialization other than `csv` and `json` from the Python standard library.
- No listening sockets. The only network call is an HTTPS POST to a user-supplied Slack incoming webhook, made only when `--slack-webhook` is passed explicitly. The synthetic demo never makes it.
- No third-party dependencies (standard library only), so there is no package supply chain to manage.
- Reports and alerts only: the toolkit has no ability to block, throttle or modify workloads.

### T6: Malicious content in input files rendered into the HTML report

| | |
|---|---|
| **Category** | Tampering / Information Disclosure (cross-site scripting) |
| **Threat** | Values from input CSVs (principal ARNs, session names, team names, usage types, model names) contain HTML or script, for example a role session name chosen by whoever assumed the role, and execute when the report is opened |
| **Impact** | Script running in the viewer's browser with access to the report contents |
| **Likelihood** | Low — requires control over an input value; role session names are caller-chosen |
| **Mitigation** | (1) Every input-derived value is HTML-escaped with `html.escape` at the point it is written into markup. (2) No input-derived value is placed into a URL, `href`, `src`, script, style or event-handler context; the only data-dependent attribute is a CSS class chosen from a fixed allowlist. (3) The report contains no scripts or external resources and sets `Content-Security-Policy: default-src 'none'; style-src 'unsafe-inline'`. (4) Unicode bidirectional overrides and isolates and other control characters are replaced with U+FFFD in the report, CSV cells and Slack text, so a name cannot be made to display as something else. (5) Unit tests and a fuzz run assert that script and markup payloads are escaped |
| **Residual risk** | Low |

### T7: Spreadsheet formula injection in CSV outputs

| | |
|---|---|
| **Category** | Tampering |
| **Threat** | A value starting with `=`, `+`, `-`, `@`, tab or carriage return in `focus_export.csv` is interpreted as a formula when opened in a spreadsheet |
| **Impact** | Formula execution or data exfiltration from the analyst's spreadsheet application |
| **Likelihood** | Low |
| **Mitigation** | Free-text cells (`ResourceId`, `x_UsageType`, `x_LineItemType`) have bidirectional-override and control characters replaced, and cells that start with a formula character are prefixed with `'`. Numeric cells are written as numbers so negative credits are preserved. Covered by unit tests |
| **Residual risk** | Low |

### T8: Malformed or oversized input files

| | |
|---|---|
| **Category** | Denial of Service / Tampering |
| **Threat** | Malformed CSV or JSON (missing columns, non-numeric costs, invalid dates, duplicate identity keys) produces wrong totals silently, or a very large file exhausts memory |
| **Impact** | Misleading attribution or budget alerts; local process failure |
| **Likelihood** | Medium for malformed input; low for resource exhaustion |
| **Mitigation** | (1) Required columns are validated up front. (2) Costs must be finite numbers (blank, `NaN` and infinity are rejected) and dates must be ISO dates with at most a time part; failures stop the run with file and line number instead of being skipped. (3) Non-UTF-8 files and malformed CSV (for example, NUL bytes) produce a clean error (exit code 2), not a traceback. (4) Duplicate identity-map keys and non-positive or non-finite budgets are rejected. (5) Rows from other services are skipped and listed by product code with row count and cost in `summary.json` and the report. (6) The standard `csv` field size limit applies. Users should pre-aggregate large exports (the example query aggregates per day) |
| **Residual risk** | Low — memory scales with input rows; documented |

### T9: Exposure of developer identities in outputs

| | |
|---|---|
| **Category** | Information Disclosure |
| **Threat** | Output files containing IAM principal ARNs, developer emails and per-person spend are committed to source control, shared broadly, or left on shared machines |
| **Impact** | Disclosure of personal data and organization structure; inappropriate use of per-person spend data |
| **Likelihood** | Medium |
| **Mitigation** | (1) `output/` and `demo-output/` are in `.gitignore`. (2) README states outputs carry the same sensitivity as the CUR data. (3) The demo uses only synthetic identities (`example.com`, documentation account `111122223333`). (4) Store outputs on encrypted storage with access limited to the people who need them, and follow your organization's policies on personal data |
| **Residual risk** | Medium — depends on how users handle outputs |

### T10: Slack webhook misuse or leakage

| | |
|---|---|
| **Category** | Information Disclosure / Spoofing |
| **Threat** | (a) The webhook URL leaks through shell history, logs or error messages. (b) A crafted URL sends alert data to an attacker-controlled host. (c) Alert text reveals spend data to a broad channel |
| **Impact** | Unauthorized posting to the channel; spend data sent to an unintended recipient |
| **Likelihood** | Low |
| **Mitigation** | (1) The webhook is used only when passed explicitly; there is no default or environment-variable fallback. (2) Only `https://hooks.slack.com/services/` (or `/triggers/`, `/workflows/`) URLs on port 443 are accepted, with no whitespace, control characters, fragment or embedded credentials; the URL is validated before any processing. (3) Every failure of the request, including unexpected exception types, is reported by exception type or HTTP status only; the URL never appears in output or errors. Covered by tests, including a malformed-URL exception that embeds the URL. (4) One summary message is sent (team names and amounts, at most 25 alerts), not raw records; Slack control characters (`<`, `>`, `&`) are escaped so identity-map values cannot trigger mentions such as `<!channel>`. (5) `--notify-since` limits repeated posts on scheduled runs. (6) README tells users to treat the URL as a secret and to post only to a restricted channel |
| **Residual risk** | Low |

### T11: Double counting or misattribution leads to wrong decisions

| | |
|---|---|
| **Category** | Tampering (integrity of results) |
| **Threat** | Claude Code spend billed through Amazon Bedrock is counted twice (CUR plus telemetry), or a wrong identity-map entry assigns spend to the wrong team |
| **Impact** | Inflated totals, false budget alerts, incorrect chargeback |
| **Likelihood** | Medium without controls |
| **Mitigation** | (1) Claude Code cost is non-additive by default (`--claude-code-billing bedrock`) and excluded from totals, budgets, anomaly detection and the FOCUS export. A test proves the CUR total is unchanged when the Claude Code file is added. (2) Unmatched spend is reported as `(unattributed)` with its percentage, never redistributed. (3) `summary.json` reports how each dollar was matched (exact, session, user, role, unmapped). (4) Account-specific role and user ARNs match only their own account, and bare names never match IAM users or roles, so one key cannot capture another account's or another kind of principal's spend. (5) Credits, refunds and taxes (`line_item_line_item_type`) are reported separately and excluded from attribution, budgets and anomalies, so a credit cannot produce negative unattributed spend or hide an overrun. (6) Anomaly detection skips days without a full 7-day window of data, so missing data is not mistaken for zero spend. (7) Budget thresholds are compared after rounding so floating-point error cannot suppress an alert. (8) README instructs users to reconcile against the invoice before chargeback. (9) (v2.1) Amounts in more than one currency, or a non-USD CUR combined with additive Claude Code cost, are rejected instead of summed; a missing currency column produces an "assumed USD" warning. (10) (v2.1) `--reconcile` compares the ingested rows with reference totals from a separate Amazon Athena query and lists every difference, so a truncated, edited or differently filtered export is visible in the report |
| **Residual risk** | Low — the billing mode remains a user declaration |

### T12: Unintended enforcement

| | |
|---|---|
| **Category** | Elevation of Privilege / Denial of Service |
| **Threat** | Alert output is wired to automation that blocks developers or workloads |
| **Impact** | Disruption of legitimate work based on lagging or misattributed data |
| **Likelihood** | Low |
| **Mitigation** | The toolkit only writes files and optionally posts one Slack message; it has no credentials and no API to block or throttle anything. README documents CUR lag and attribution limits so alerts are treated as signals, not enforcement |
| **Residual risk** | Low |

### T13: Tampered or stale alert state file (v2.1)

| | |
|---|---|
| **Category** | Tampering / Repudiation |
| **Threat** | The `--state-file` JSON is edited, corrupted, or shared between unrelated runs, so alerts are suppressed (marked as already posted), re-posted, or falsely reported as retracted |
| **Impact** | A budget or anomaly alert is not posted to Slack, or a retraction is posted for a condition that still holds |
| **Likelihood** | Low (the file lives with the reports, under the user's control) |
| **Mitigation** | (1) The state file only affects Slack posting and the `new`/`previously_reported` label; every alert is always recomputed from the export and written to `alerts.jsonl` and the report, whatever the state says. (2) The file is validated on load (version, structure); anything else stops the run with an error instead of being partly trusted. (3) It is written atomically (temporary file in the same directory, then rename), so a crash leaves the previous file intact. (4) An alert is marked posted only after Slack accepts the message. (5) Alerts are only retracted when the current export's billed usage could have reproduced them (the date and its anomaly window are in the data, or the budget month is covered from its first day), so shrinking the export window does not produce false retractions; forecasts are never retracted, so a projection that moves around the budget is posted once, not repeatedly. (6) README tells users to keep the file with the reports and to delete it to start over |
| **Residual risk** | Low — a user who can edit the state file can also edit the inputs |

### T14: Untrusted reference totals file (v2.1)

| | |
|---|---|
| **Category** | Tampering / Denial of Service |
| **Threat** | The `--reconcile` CSV is malformed, oversized or edited to hide a discrepancy |
| **Impact** | Misleading "match" status, or a crash |
| **Likelihood** | Low |
| **Mitigation** | (1) It is parsed with the same strict reader as the other inputs (UTF-8, required columns, finite numbers, `YYYY-MM` periods), and an empty file is rejected. (2) Its values are rendered with the same HTML escaping and character neutralization as other inputs. (3) Reconciliation is a consistency check between two queries on the same CUR table, documented as not an invoice reconciliation |
| **Residual risk** | Low |

---

## Security Controls Summary

| Control | Implementation | Status |
|---------|---------------|--------|
| Encryption at rest (Amazon S3) | SSE-S3 or SSE-KMS on Cost and Usage Report bucket | Documented in manual_setup.md |
| Encryption at rest (Amazon Athena results) | Workgroup encryption configuration | Documented in manual_setup.md |
| Encryption at rest (AWS Glue catalog) | AWS Glue Data Catalog encryption settings | Documented in manual_setup.md |
| Encryption in transit | All AWS API calls use TLS; bucket policy denies non-HTTPS | Documented in manual_setup.md |
| Access control | Least-privilege IAM policy | Documented in README.md |
| Public access prevention | Amazon S3 Block Public Access | Documented in manual_setup.md |
| Audit logging | AWS CloudTrail for API calls and data events | Documented in manual_setup.md |
| Data integrity | Amazon S3 versioning recommendation | Documented in threat T3 |
| Key management | AWS Key Management Service (AWS KMS) strategy | Documented in manual_setup.md |
| Output encoding (v2 HTML report) | `html.escape` at every sink, no scripts, restrictive Content-Security-Policy | Implemented in `cost_governance/report.py`; unit tested |
| CSV formula injection (v2) | Formula-prefix neutralization on free-text cells | Implemented in `cost_governance/focus.py`; unit tested |
| Input validation (v2) | Required columns, strict number/date parsing, duplicate-key and budget checks | Implemented in `cost_governance/adapters.py`, `identity.py`, `guardrails.py`; unit tested |
| Alert state integrity (v2.1) | Validated on load, atomic write, marked posted only after a successful post; alerts always recomputed | Implemented in `cost_governance/state.py`; unit tested |
| Export reconciliation (v2.1) | Reference totals compared by billing period, line item type, account and currency | Implemented in `cost_governance/reconcile.py`; unit tested |
| Egress restriction (v2) | Optional Slack webhook only, `https://hooks.slack.com` allowlist, URL never logged | Implemented in `cost_governance/alerts.py`; unit tested |
| Least privilege (v2) | No AWS credentials, no AWS calls, no shell execution, no third-party packages | By design |
| Output handling (v2) | Output folders git-ignored; sensitivity documented | `.gitignore`, README.md |

---

## Assumptions

1. All resources are deployed within a single AWS account
2. Users authenticate via IAM (IAM users, roles, or AWS IAM Identity Center)
3. The Amazon S3 bucket is not shared with external accounts
4. This is sample code for educational purposes — production deployments require additional controls based on organizational requirements
5. (v2) The toolkit runs on a workstation or CI runner controlled by the user, and input files come from the user's own CUR export and Claude Code telemetry
6. (v2) Users choose the Claude Code billing mode correctly for their setup; the toolkit cannot verify it
