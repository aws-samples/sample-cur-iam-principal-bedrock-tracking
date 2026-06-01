# Analyzing Granular Cost Attribution for Amazon Bedrock via Athena

Demonstrates how to query AWS Cost and Usage Reports (CUR 2.0) with Amazon Athena to attribute Amazon Bedrock costs to individual IAM principals.

Answers questions like:
- Which IAM user/role is driving our Bedrock bill?
- How much did principal X spend on Bedrock last month?

---

## Quick Start

This repo is driven by an AI coding agent. `agent.md` walks it through checking prereqs, setting up missing pieces, and running the query.

1. Clone the repo and edit `CUR_BUCKET` / `CUR_REGION` in `agent.md`.
2. Launch Claude Code (`claude`) or Kiro CLI (`kiro`) in this directory.
3. Prompt:
   > Read agent.md and follow its workflow to set up CUR 2.0 tracking and run the Bedrock-by-principal query for the current month.

Prefer doing it by hand? See [`manual_setup.md`](./manual_setup.md).

---

## Prerequisites

- AWS CLI authenticated with permissions for Glue, S3, Athena
- CUR data in `us-east-1`

---

## Files

| File | Purpose |
|---|---|
| [`agent.md`](./agent.md) | Steering prompt for Claude Code / Kiro CLI |
| [`manual_setup.md`](./manual_setup.md) | Manual step-by-step setup |

---

## Note for existing users

If you previously set up CUR tracking with a Glue crawler, Lambda triggers, or an EventBridge schedule — **you don't need any of that**. This approach uses Athena partition projection, so new billing periods are queryable the moment BCM delivers files, with zero ongoing infrastructure.

---

## Important

This is sample code for educational purposes only. You should work with your security and legal teams to meet your organizational security, regulatory, and compliance requirements before deployment.

## Security

See [CONTRIBUTING](CONTRIBUTING.md#security-issue-notifications) for more information.

## License

This library is licensed under the MIT-0 License. See the LICENSE file.
