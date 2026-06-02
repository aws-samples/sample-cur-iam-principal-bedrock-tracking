# Analyzing Granular Cost Attribution for Amazon Bedrock via Amazon Athena

Demonstrates how to query Cost and Usage Report data exported from AWS Billing and Cost Management with Amazon Athena to attribute Amazon Bedrock costs to individual AWS Identity and Access Management (IAM) principals.

Answers questions like:
- Which IAM user/role is driving our Amazon Bedrock bill?
- How much did principal X spend on Amazon Bedrock last month?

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

1. Clone the repo and edit `CUR_BUCKET` / `CUR_REGION` in `agent.md`.
2. Launch Claude Code (`claude`) or Kiro CLI (`kiro`) in this directory.
3. Prompt:
   > Read agent.md and follow its workflow to set up Cost and Usage Report tracking and run the Amazon Bedrock-by-principal query for the current month.

Prefer doing it by hand? See [`manual_setup.md`](./manual_setup.md).

---

## Prerequisites

- AWS Command Line Interface (AWS CLI) authenticated with permissions for AWS Glue, Amazon S3, and Amazon Athena (see [Required IAM Permissions](#required-iam-permissions) below)
- Cost and Usage Report data in `us-east-1`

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

## Files

| File | Purpose |
|---|---|
| [`agent.md`](./agent.md) | Steering prompt for Claude Code / Kiro CLI |
| [`manual_setup.md`](./manual_setup.md) | Manual step-by-step setup |
| [`THREAT_MODEL.md`](./THREAT_MODEL.md) | Security threat analysis (STRIDE) |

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
