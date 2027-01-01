"""GenAI cost governance toolkit (v2 of the CUR IAM-principal Amazon Bedrock sample).

Local, standard-library-only command line tool that:

* ingests Amazon Bedrock rows from a Cost and Usage Report (CUR 2.0) export
  queried with Amazon Athena, and an optional Claude Code usage CSV in the
  toolkit's own import format;
* maps IAM principals (ARNs, role sessions, users) and Claude Code user IDs
  to developer / team / project through an identity map;
* produces an attribution summary (JSON + HTML), per-team monthly budget
  alerts, daily anomaly alerts, a FOCUS-aligned CSV export and a list of
  unattributed principals with suggested identity-map keys;
* optionally reconciles the export against reference totals and keeps
  alert state between scheduled runs.

It never calls AWS, never blocks or throttles workloads, and only makes a
network call when the user explicitly passes a Slack webhook URL.

This is sample code. Evaluate it before use with production accounts or data.
"""

__version__ = "2.1.1"
