# Security Scan Results

## v2 Cost Governance Toolkit

AWS Slingshot approved the Open Source scan of commit
`2d4181725180436c25cc80ca1cd2e725fc86b9ea` on 2027-01-01. All Slingshot
security validations passed, with zero high-severity findings. The scan covered
`sample-cur-v2-2d41817.zip`, including the Python toolkit, tests, and GitHub
Actions workflow. The scan result applies to the contents of that archive.

See the [v2 threat model](THREAT_MODEL.md#v2-cost-governance-toolkit-cost_governance)
for the security analysis of the toolkit.

## v1 documentation-only release (historical)

The v1 results and attestation below cover the documentation-only repository
scanned on 2026-06-02.

### Scan Summary

| Scanner | Target | Result | Date |
|---------|--------|--------|------|
| AWS Slingshot | All repository files | All findings remediated (4 scans) | 2026-06-02 |
| Manual review | Bash snippets (embedded in .md) | No standalone scripts; inline commands reviewed | 2026-06-02 |
| Manual review | SQL statements (embedded in .md) | Read-only queries; no DDL injection vectors | 2026-06-02 |

### Repository Characteristics

The v1 snapshot contains **documentation only** — no standalone executable code files (no `.sh`, `.py`, `.js`, etc.). All bash commands and SQL queries are embedded in Markdown files as instructional examples for users to copy and adapt.

### Analysis of Embedded Code

#### Bash commands (in agent.md and manual_setup.md)

- **Input validation:** Configuration variables (`CUR_BUCKET`, `CUR_REGION`) are validated against regex patterns before use
- **No shell injection vectors:** All AWS CLI commands use positional arguments and JSON payloads; no user-controlled string interpolation into shell commands
- **No secrets:** No hardcoded credentials, access keys, or tokens
- **AWS CLI only:** All commands use the AWS CLI with standard authentication (inherited from environment)

#### SQL statements (in agent.md and manual_setup.md)

- **Read-only queries:** All `SELECT` statements are read-only aggregations
- **DDL is static:** The `CREATE EXTERNAL TABLE` DDL uses placeholder values (`<BUCKET>`) that require manual substitution
- **No dynamic SQL construction:** No string concatenation or injection vectors
- **Parameterized partition filter:** `billing_period` filter uses `DATE_FORMAT(CURRENT_DATE, '%Y-%m')` — a server-side function, not user input

### Findings Addressed

All Critical and High findings from the AWS Slingshot security scan have been reviewed and addressed:

1. **AWS Service Name Standards** — All service names now use official naming (Amazon Bedrock, AWS Glue, Amazon Athena, AWS Billing and Cost Management)
2. **Security documentation** — Shared Responsibility Model, encryption guidance, and least-privilege IAM policy documented
3. **Threat model** — STRIDE-based threat analysis created (see THREAT_MODEL.md)
4. **Input validation** — Bash variable validation added
5. **Encryption guidance** — S3, Amazon Athena, and AWS Glue encryption documented
6. **Legal disclaimers** — Added to all documentation files

### Attestation

The v1 snapshot was scanned using AWS Slingshot automated security validation. All identified findings have been remediated or documented with justification. The v1 snapshot contains no executable code — only documentation with instructional code snippets.
