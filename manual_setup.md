# Cost and Usage Report Amazon Athena Setup Guide

Query Cost and Usage Report data from AWS Billing and Cost Management via Amazon Athena using partition projection.

## Important

This is sample code for educational purposes only. Work with your security and legal teams to meet your organizational security, regulatory, and compliance requirements before deployment. See [LICENSE](LICENSE) for licensing information.

## Configuration

Set these variables before running any commands below:

```bash
export CUR_BUCKET="<your-cur-bucket>"
export CUR_REGION="us-east-1"
export CUR_DATA_PREFIX="curdata/curexport/curexport/data/"   # <path prefix>/<export name>/data/
```

Validate your configuration before proceeding:

```bash
if [[ ! "$CUR_BUCKET" =~ ^[a-z0-9][a-z0-9.-]*[a-z0-9]$ ]]; then
  echo "Error: Invalid bucket name format"
  exit 1
fi
if [[ ! "$CUR_REGION" =~ ^[a-z]{2}-[a-z]+-[0-9]+$ ]]; then
  echo "Error: Invalid AWS region format"
  exit 1
fi
```

---

## Security Considerations

This sample handles sensitive billing data, including AWS Identity and Access Management (IAM) principal identifiers and account information. Review the following before proceeding.

**AWS responsibilities (security of the cloud):** AWS secures the underlying infrastructure for Amazon Simple Storage Service (Amazon S3), Amazon Athena, AWS Glue, and AWS Billing and Cost Management.

**Customer responsibilities (security in the cloud):**
- Enable Amazon S3 bucket encryption at rest for the Cost and Usage Report bucket
- Enable Amazon S3 Block Public Access
- Configure bucket policies to restrict access to authorized principals only
- Enforce TLS-only access via bucket policy
- Use IAM policies with least privilege for AWS Glue and Amazon Athena operations
- Enable encryption for Amazon Athena query results (configure in workgroup settings)
- Enable AWS CloudTrail logging for access auditing

For more information, see the [AWS Shared Responsibility Model](https://aws.amazon.com/compliance/shared-responsibility-model/).

### Amazon S3 bucket security configuration

Run the following before Step 1 to secure the Cost and Usage Report bucket:

**Enable Amazon S3 Block Public Access:**
```bash
aws s3api put-public-access-block \
  --bucket $CUR_BUCKET \
  --public-access-block-configuration \
    BlockPublicAcls=true,IgnorePublicAcls=true,BlockPublicPolicy=true,RestrictPublicBuckets=true \
  --region $CUR_REGION
```

**Enable default encryption:**
```bash
aws s3api put-bucket-encryption \
  --bucket $CUR_BUCKET \
  --server-side-encryption-configuration \
    '{"Rules":[{"ApplyServerSideEncryptionByDefault":{"SSEAlgorithm":"AES256"},"BucketKeyEnabled":true}]}' \
  --region $CUR_REGION
```

**Enforce TLS-only access (deny non-HTTPS requests):**
```bash
# A bucket has one policy and put-bucket-policy replaces it, so merge into the
# existing one. Runs in a subshell: an error stops it without closing your shell.
(
set -euo pipefail
if ! current=$(aws s3api get-bucket-policy --bucket "$CUR_BUCKET" --region "$CUR_REGION" \
    --query Policy --output text 2>&1); then
  case "$current" in
    *NoSuchBucketPolicy*) current='{"Version":"2012-10-17","Statement":[]}' ;;
    *) echo "$current" >&2; exit 1 ;;
  esac
fi
merged=$(printf '%s' "$current" | python3 -c '
import json, os, sys
policy = json.load(sys.stdin)
arn = "arn:aws:s3:::" + os.environ["CUR_BUCKET"]
deny = {"Sid": "DenyInsecureTransport", "Effect": "Deny", "Principal": "*",
        "Action": "s3:*", "Resource": [arn + "/*", arn],
        "Condition": {"Bool": {"aws:SecureTransport": "false"}}}
statements = policy["Statement"]
if isinstance(statements, dict):
    statements = [statements]
policy["Statement"] = [s for s in statements if s.get("Sid") != deny["Sid"]] + [deny]
print(json.dumps(policy))
')
aws s3api put-bucket-policy --bucket "$CUR_BUCKET" --region "$CUR_REGION" --policy "$merged"
)
```

If you ran an earlier version of this command, check that the bucket policy still allows Data Exports to write ([required policy](https://docs.aws.amazon.com/cur/latest/userguide/dataexports-s3-bucket.html)).

**Enable Amazon S3 access logging:**
```bash
aws s3api put-bucket-logging --bucket $CUR_BUCKET --region $CUR_REGION \
  --bucket-logging-status '{
    "LoggingEnabled": {
      "TargetBucket": "<your-logging-bucket>",
      "TargetPrefix": "s3-access-logs/cur-bucket/"
    }
  }'
```

### Amazon Athena query result encryption

Configure your Amazon Athena workgroup to encrypt query results:

```bash
aws athena update-work-group \
  --work-group primary \
  --configuration-updates \
    ResultConfigurationUpdates='{EncryptionConfiguration={EncryptionOption=SSE_S3}}' \
  --region $CUR_REGION
```

For stronger security, use SSE-KMS with a customer-managed key from AWS Key Management Service (AWS KMS):
```bash
aws athena update-work-group \
  --work-group primary \
  --configuration-updates \
    ResultConfigurationUpdates='{EncryptionConfiguration={EncryptionOption=SSE_KMS,KmsKey=arn:aws:kms:REGION:ACCOUNT:key/KEY-ID}}' \
  --region $CUR_REGION
```

### AWS Glue Data Catalog encryption

```bash
aws glue put-data-catalog-encryption-settings --region $CUR_REGION \
  --data-catalog-encryption-settings \
    '{"EncryptionAtRest":{"CatalogEncryptionMode":"SSE-KMS-WITH-SERVICE-ROLE"}}'
```

### AWS CloudTrail logging

Enable AWS CloudTrail data event logging to audit access to billing data:

```bash
aws cloudtrail put-event-selectors --trail-name <your-trail-name> \
  --event-selectors '[{
    "ReadWriteType": "All",
    "IncludeManagementEvents": true,
    "DataResources": [{
      "Type": "AWS::S3::Object",
      "Values": ["arn:aws:s3:::'"$CUR_BUCKET"'/"]
    }]
  }]' \
  --region $CUR_REGION
```

If you do not have an existing trail, create one first:
```bash
aws cloudtrail create-trail \
  --name cur-audit-trail \
  --s3-bucket-name <your-logging-bucket> \
  --is-multi-region-trail \
  --region $CUR_REGION

aws cloudtrail start-logging --name cur-audit-trail --region $CUR_REGION
```

### Key management strategy

When choosing an encryption approach for this sample:

- **Use SSE-S3 (AES-256)** for basic encryption at rest with no additional key management overhead. Suitable when you do not have compliance requirements mandating customer-managed keys.
- **Use SSE-KMS with a customer-managed key** when you need audit trails of key usage via AWS CloudTrail, fine-grained access control via key policies, or compliance requirements that mandate customer-managed keys.

If using AWS KMS:
- **Key rotation:** Enable automatic annual key rotation for customer-managed keys:
  ```bash
  aws kms enable-key-rotation --key-id <key-id> --region $CUR_REGION
  ```
- **Key access controls:** Restrict `kms:Decrypt` permissions to only the IAM roles that need to query the data. Include conditions such as `kms:ViaService` to limit key usage to specific AWS services.
- **Key lifecycle:** Before deleting a key, disable it and observe a minimum 30-day waiting period. Use `aws kms schedule-key-deletion --pending-window-in-days 30` to allow recovery if needed.
- **Reference:** See [AWS KMS best practices](https://docs.aws.amazon.com/kms/latest/developerguide/best-practices.html) for additional guidance.

---

## Overview

1. Create AWS Glue database
2. Create Amazon Athena table with partition projection
3. Query — new billing periods are automatically queryable forever

**All resources must be in `$CUR_REGION`** (same region as the Amazon S3 bucket).

---

## Prerequisites

- AWS Command Line Interface (AWS CLI) configured with permissions per the [Required IAM Permissions](README.md#required-iam-permissions) section
- AWS Billing and Cost Management Data Export created per Step 0 below, with IAM principal enabled
- Cost and Usage Report data delivered to Amazon S3: `s3://$CUR_BUCKET/$CUR_DATA_PREFIX`
- Folder structure follows Hive-style partitioning: `data/BILLING_PERIOD=YYYY-MM/`

---

## Step 0: Create the AWS Billing and Cost Management Data Export

Before setting up Amazon Athena, you need an AWS Billing and Cost Management Data Export configured with IAM principal tracking enabled. Do this once in the AWS console.

1. Go to **AWS Billing and Cost Management console** → **Data Exports** → **Create export**
2. Select export type: **Standard data export** (Cost and Usage Report 2.0 format)
3. Enter an **export name** (e.g. `curexport`)
4. Under **Data table configurations**:
   - Check **Include resource IDs**
   - Check **Include caller identity (IAM principal) allocation data** ← required for `line_item_iam_principal` column
   - Set **Time granularity** to `Hourly` or `Daily`
5. **Compression type**: select **Parquet**
6. **File versioning**: select **Overwrite existing data export file** (saves Amazon S3 cost)
7. Under **S3 storage settings**:
   - Set bucket to `$CUR_BUCKET`
   - Set path prefix to `curdata/curexport`
8. Click **Create**

AWS Billing and Cost Management will deliver the first export within 24 hours. Files land under the path prefix **plus the export name** (`curdata/curexport` + `curexport`):
```
s3://$CUR_BUCKET/curdata/curexport/curexport/data/BILLING_PERIOD=YYYY-MM/
```

> If "Include caller identity (IAM principal) allocation data" is not checked, the `line_item_iam_principal` column will be empty for all rows and Amazon Bedrock-by-principal queries will return no results.

---

## Step 1: Create AWS Glue Database

```bash
aws glue create-database \
  --region $CUR_REGION \
  --database-input '{"Name": "cur_database", "Description": "Database for Cost and Usage Report data"}'
```

---

## Step 2: Create Amazon Athena Table with Partition Projection

The Cost and Usage Report schema is standardized by AWS — the DDL below works for any Standard Data Export.

> Update `projection.billing_period.range` start date if your Cost and Usage Report data goes back further than `2026-04`.

```sql
CREATE EXTERNAL TABLE cur_database.curexport (
  bill_bill_type STRING,
  bill_billing_entity STRING,
  bill_billing_period_end_date TIMESTAMP,
  bill_billing_period_start_date TIMESTAMP,
  bill_invoice_id STRING,
  bill_invoicing_entity STRING,
  bill_payer_account_id STRING,
  bill_payer_account_name STRING,
  cost_category MAP<STRING,STRING>,
  discount MAP<STRING,DOUBLE>,
  discount_bundled_discount DOUBLE,
  discount_total_discount DOUBLE,
  identity_line_item_id STRING,
  identity_time_interval STRING,
  line_item_availability_zone STRING,
  line_item_blended_cost DOUBLE,
  line_item_blended_rate STRING,
  line_item_currency_code STRING,
  line_item_iam_principal STRING,
  line_item_legal_entity STRING,
  line_item_line_item_description STRING,
  line_item_line_item_type STRING,
  line_item_net_unblended_cost DOUBLE,
  line_item_net_unblended_rate STRING,
  line_item_normalization_factor DOUBLE,
  line_item_normalized_usage_amount DOUBLE,
  line_item_operation STRING,
  line_item_product_code STRING,
  line_item_tax_type STRING,
  line_item_unblended_cost DOUBLE,
  line_item_unblended_rate STRING,
  line_item_usage_account_id STRING,
  line_item_usage_account_name STRING,
  line_item_usage_amount DOUBLE,
  line_item_usage_end_date TIMESTAMP,
  line_item_usage_start_date TIMESTAMP,
  line_item_usage_type STRING,
  line_item_user_identifier STRING,
  pricing_currency STRING,
  pricing_lease_contract_length STRING,
  pricing_offering_class STRING,
  pricing_public_on_demand_cost DOUBLE,
  pricing_public_on_demand_rate STRING,
  pricing_purchase_option STRING,
  pricing_rate_code STRING,
  pricing_rate_id STRING,
  pricing_term STRING,
  pricing_unit STRING,
  product MAP<STRING,STRING>,
  product_comment STRING,
  product_fee_code STRING,
  product_fee_description STRING,
  product_from_location STRING,
  product_from_location_type STRING,
  product_from_region_code STRING,
  product_instance_family STRING,
  product_instance_type STRING,
  product_instancesku STRING,
  product_location STRING,
  product_location_type STRING,
  product_operation STRING,
  product_pricing_unit STRING,
  product_product_family STRING,
  product_region_code STRING,
  product_servicecode STRING,
  product_sku STRING,
  product_to_location STRING,
  product_to_location_type STRING,
  product_to_region_code STRING,
  product_usagetype STRING,
  reservation_amortized_upfront_cost_for_usage DOUBLE,
  reservation_amortized_upfront_fee_for_billing_period DOUBLE,
  reservation_availability_zone STRING,
  reservation_effective_cost DOUBLE,
  reservation_end_time STRING,
  reservation_modification_status STRING,
  reservation_net_amortized_upfront_cost_for_usage DOUBLE,
  reservation_net_amortized_upfront_fee_for_billing_period DOUBLE,
  reservation_net_effective_cost DOUBLE,
  reservation_net_recurring_fee_for_usage DOUBLE,
  reservation_net_unused_amortized_upfront_fee_for_billing_period DOUBLE,
  reservation_net_unused_recurring_fee DOUBLE,
  reservation_net_upfront_value DOUBLE,
  reservation_normalized_units_per_reservation STRING,
  reservation_number_of_reservations STRING,
  reservation_recurring_fee_for_usage DOUBLE,
  reservation_reservation_a_r_n STRING,
  reservation_start_time STRING,
  reservation_subscription_id STRING,
  reservation_total_reserved_normalized_units STRING,
  reservation_total_reserved_units STRING,
  reservation_units_per_reservation STRING,
  reservation_unused_amortized_upfront_fee_for_billing_period DOUBLE,
  reservation_unused_normalized_unit_quantity DOUBLE,
  reservation_unused_quantity DOUBLE,
  reservation_unused_recurring_fee DOUBLE,
  reservation_upfront_value DOUBLE,
  resource_tags MAP<STRING,STRING>,
  savings_plan_amortized_upfront_commitment_for_billing_period DOUBLE,
  savings_plan_end_time STRING,
  savings_plan_instance_type_family STRING,
  savings_plan_net_amortized_upfront_commitment_for_billing_period DOUBLE,
  savings_plan_net_recurring_commitment_for_billing_period DOUBLE,
  savings_plan_net_savings_plan_effective_cost DOUBLE,
  savings_plan_offering_type STRING,
  savings_plan_payment_option STRING,
  savings_plan_purchase_term STRING,
  savings_plan_recurring_commitment_for_billing_period DOUBLE,
  savings_plan_region STRING,
  savings_plan_savings_plan_a_r_n STRING,
  savings_plan_savings_plan_effective_cost DOUBLE,
  savings_plan_savings_plan_rate DOUBLE,
  savings_plan_start_time STRING,
  savings_plan_total_commitment_to_date DOUBLE,
  savings_plan_used_commitment DOUBLE,
  tags MAP<STRING,STRING>
)
PARTITIONED BY (billing_period STRING)
STORED AS PARQUET
-- Replace <BUCKET> and <REGION> with your actual values before running
LOCATION 's3://<BUCKET>/curdata/curexport/curexport/data/'
TBLPROPERTIES (
  'projection.enabled'                      = 'true',
  'projection.billing_period.type'          = 'date',
  'projection.billing_period.format'        = 'yyyy-MM',
  'projection.billing_period.range'         = '2026-04,NOW',
  'projection.billing_period.interval'      = '1',
  'projection.billing_period.interval.unit' = 'MONTHS',
  'storage.location.template'               = 's3://<BUCKET>/curdata/curexport/curexport/data/BILLING_PERIOD=${billing_period}/'
)
```

---

## Step 3: Query in Amazon Athena

New billing periods (e.g. `2026-05`) are automatically queryable the moment AWS Billing and Cost Management delivers files — no crawler re-runs needed.

### Sanity check — total cost for current billing period
```sql
SELECT billing_period, SUM(line_item_unblended_cost) AS total_cost
FROM cur_database.curexport
WHERE billing_period = DATE_FORMAT(CURRENT_DATE, '%Y-%m')
GROUP BY billing_period
```

### Amazon Bedrock cost by IAM principal
```sql
SELECT
    line_item_iam_principal,
    line_item_usage_type,
    SUM(line_item_usage_amount) AS total_usage_amount,
    SUM(line_item_unblended_cost) AS total_cost
FROM cur_database.curexport
WHERE billing_period = DATE_FORMAT(CURRENT_DATE, '%Y-%m')
    AND line_item_product_code IN ('AmazonBedrock', 'AmazonBedrockService')
    AND line_item_iam_principal IS NOT NULL
    AND line_item_iam_principal != ''
GROUP BY line_item_iam_principal, line_item_usage_type
ORDER BY total_cost DESC
```

> Note: The Amazon Bedrock product code varies between accounts — sometimes it's `AmazonBedrock`, other times `AmazonBedrockService`. Using `IN (...)` covers both.

### All product codes (useful for exploring what's in the data)
```sql
SELECT line_item_product_code, COUNT(*) AS row_count
FROM cur_database.curexport
WHERE billing_period = DATE_FORMAT(CURRENT_DATE, '%Y-%m')
GROUP BY line_item_product_code
ORDER BY row_count DESC
```

---

## Note for existing users

If you previously set this up with an AWS Glue crawler, AWS Lambda triggers, or Amazon EventBridge scheduled automation, you can remove all of that. Partition projection makes every future billing period queryable automatically with no ongoing infrastructure.
