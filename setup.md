# CUR Athena Setup Guide

Query AWS Cost and Usage Report (CUR / BCM Data Exports) data via Athena using partition projection — no ongoing crawlers, schedulers, or Lambda functions needed after initial setup.

## Configuration

Set these variables before running any commands below:

```bash
export CUR_BUCKET="cur-abhshia-llmprod-950315822044-us-east-1-an"
export CUR_REGION="us-east-1"
export CUR_DATA_PREFIX="curdata/curexport/data/"
```

---

## Step 0: Create the BCM Data Export (CUR 2.0)

Before setting up Athena, you need a BCM Data Export configured with IAM principal tracking enabled. Do this once in the AWS console.

1. Go to **Billing and Cost Management console** → **Data Exports** → **Create export**
2. Select export type: **Standard data export** (this is CUR 2.0)
3. Enter an **export name** (e.g. `curexport`)
4. Under **Data table configurations**:
   - Check **Include resource IDs**
   - Check **Include caller identity (IAM principal)** ← required for `line_item_iam_principal` column
   - Set **Time granularity** to `Hourly` or `Daily`
5. **Compression type**: select **Parquet**
6. **File versioning**: select **Overwrite existing data export file** (saves S3 cost)
7. Under **S3 storage settings**:
   - Set bucket to `$CUR_BUCKET`
   - Set path prefix to `curdata/curexport`
8. Click **Create**

BCM will deliver the first export within 24 hours. Files land at:
```
s3://$CUR_BUCKET/curdata/curexport/data/BILLING_PERIOD=YYYY-MM/
```

> If "Include caller identity (IAM principal)" is not checked, the `line_item_iam_principal` column will be empty for all rows and Bedrock-by-principal queries will return no results.

---

## Overview

1. Create Glue database
2. Create Athena table with partition projection
3. Query — new billing periods are automatically queryable forever

**All resources must be in `$CUR_REGION`** (same region as the S3 bucket).

---

## Prerequisites

- AWS CLI configured with sufficient permissions (Glue, S3, Athena)
- BCM Data Export created per Step 0 above, with IAM principal enabled
- CUR data delivered to S3: `s3://$CUR_BUCKET/$CUR_DATA_PREFIX`
- Folder structure follows Hive-style partitioning: `data/BILLING_PERIOD=YYYY-MM/`

---

## Step 1: Create Glue Database

```bash
aws glue create-database \
  --region $CUR_REGION \
  --database-input '{"Name": "cur_database", "Description": "Database for AWS Cost and Usage Report"}'
```

---

## Step 2: Create Athena Table with Partition Projection

The CUR 2.0 schema is standardized by AWS — the DDL below works for any Standard Data Export.

> Update `projection.billing_period.range` start date if your CUR data goes back further than `2026-04`.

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
LOCATION 's3://<BUCKET>/curdata/curexport/data/'
TBLPROPERTIES (
  'projection.enabled'                      = 'true',
  'projection.billing_period.type'          = 'date',
  'projection.billing_period.format'        = 'yyyy-MM',
  'projection.billing_period.range'         = '2026-04,NOW',
  'projection.billing_period.interval'      = '1',
  'projection.billing_period.interval.unit' = 'MONTHS',
  'storage.location.template'               = 's3://<BUCKET>/curdata/curexport/data/BILLING_PERIOD=${billing_period}/'
)
```

---

## Step 3: Query in Athena

New billing periods (e.g. `2026-05`) are automatically queryable the moment BCM delivers files — no crawler re-runs needed.

### Sanity check — total cost by billing period
```sql
SELECT billing_period, SUM(line_item_unblended_cost) AS total_cost
FROM cur_database.curexport
WHERE billing_period = '2026-04'
GROUP BY billing_period
```

### Bedrock cost by IAM principal
```sql
SELECT
    line_item_iam_principal,
    line_item_usage_type,
    SUM(line_item_unblended_cost) AS total_cost
FROM cur_database.curexport
WHERE billing_period = DATE_FORMAT(CURRENT_DATE, '%Y-%m')  
    AND line_item_product_code = 'AmazonBedrockService'
    AND line_item_iam_principal IS NOT NULL
    AND line_item_iam_principal != ''
GROUP BY line_item_iam_principal, line_item_usage_type
ORDER BY total_cost DESC
```

> Note: The Bedrock product code in BCM Data Exports is `AmazonBedrockService`, not `AmazonBedrock`.

### All product codes (useful for exploring what's in the data)
```sql
SELECT line_item_product_code, COUNT(*) AS row_count
FROM cur_database.curexport
WHERE billing_period = '2026-04'
GROUP BY line_item_product_code
ORDER BY row_count DESC
```

---

## Why Not Use the CFN Template?

`cur-athena-setup.yaml` sets up full automation (S3 event notifications, Lambda triggers, scheduled crawler). That's unnecessary here because:

- The CUR 2.0 schema is standardized — no schema discovery needed
- New partitions (`BILLING_PERIOD=YYYY-MM`) are handled automatically by partition projection
- No crawler re-runs are needed after initial table creation

---

## Appendix: Schema Discovery (only needed if AWS adds new columns)

If AWS updates the CUR 2.0 schema in the future and you need to rediscover columns, there are two approaches.

### Option A: pyarrow (no AWS resources needed)

```bash
pip install pyarrow boto3

# Find a parquet file
aws s3 ls s3://$CUR_BUCKET/${CUR_DATA_PREFIX}$(date +%Y-%m)/ --recursive | head -1

# Download it
aws s3 cp s3://$CUR_BUCKET/<path-to-file>.parquet /tmp/cur_sample.parquet

# Print schema
python3 -c "
import pyarrow.parquet as pq
schema = pq.read_schema('/tmp/cur_sample.parquet')
for field in schema:
    print(field.name, field.type)
"
```

### Option B: Glue Crawler

```bash
# Create IAM role
aws iam create-role \
  --role-name CURGlueCrawlerRole \
  --assume-role-policy-document '{
    "Version": "2012-10-17",
    "Statement": [{"Effect": "Allow", "Principal": {"Service": "glue.amazonaws.com"}, "Action": "sts:AssumeRole"}]
  }'

aws iam attach-role-policy \
  --role-name CURGlueCrawlerRole \
  --policy-arn arn:aws:iam::aws:policy/service-role/AWSGlueServiceRole

aws iam put-role-policy \
  --role-name CURGlueCrawlerRole \
  --policy-name CURBucketAccess \
  --policy-document '{
    "Version": "2012-10-17",
    "Statement": [{"Effect": "Allow", "Action": ["s3:GetObject", "s3:ListBucket"],
    "Resource": ["arn:aws:s3:::$CUR_BUCKET", "arn:aws:s3:::$CUR_BUCKET/*"]}]
  }'

# Create and run crawler
aws glue create-crawler \
  --region $CUR_REGION \
  --name CURDataCrawler \
  --role CURGlueCrawlerRole \
  --database-name cur_database \
  --targets '{"S3Targets": [{"Path": "s3://$CUR_BUCKET/curdata/curexport/data/"}]}'

aws glue start-crawler --region $CUR_REGION --name CURDataCrawler

# Poll until READY / SUCCEEDED
aws glue get-crawler --region $CUR_REGION --name CURDataCrawler \
  --query 'Crawler.{State:State,LastStatus:LastCrawl.Status}'

# Get schema (table will be named "data")
aws glue get-table \
  --region $CUR_REGION \
  --database-name cur_database \
  --name data \
  --query 'Table.StorageDescriptor.Columns[*].{Name:Name,Type:Type}'

# Cleanup after use
aws glue delete-crawler --region $CUR_REGION --name CURDataCrawler
aws glue delete-table --region $CUR_REGION --database-name cur_database --name data
aws iam detach-role-policy --role-name CURGlueCrawlerRole --policy-arn arn:aws:iam::aws:policy/service-role/AWSGlueServiceRole
aws iam delete-role-policy --role-name CURGlueCrawlerRole --policy-name CURBucketAccess
aws iam delete-role --role-name CURGlueCrawlerRole
```

> The crawler names the table `data` (after the S3 folder). Delete it after extracting the schema — use the `curexport` table for all queries.
