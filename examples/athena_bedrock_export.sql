-- Export Amazon Bedrock rows from the cur_database.curexport table (see manual_setup.md)
-- in the column layout the toolkit reads. Column names are kept verbatim from CUR 2.0;
-- the toolkit does not derive model or token counts from line_item_usage_type.
--
-- Replace the billing periods, run in Amazon Athena, then download the result CSV and pass
-- it to: python3 -m cost_governance report --cur <file.csv> ...
-- Include the previous billing period: anomaly detection needs 7 earlier days of data, so
-- with a single month the first 7 days of that month are not evaluated.
-- Read-only query. Rows are aggregated per day to keep the export small.
-- line_item_line_item_type lets the toolkit report credits, refunds and taxes separately
-- from usage. Empty principals are kept on purpose so unattributed spend stays visible.
-- line_item_net_unblended_cost (after discounts; needed for --cost-basis net),
-- line_item_usage_account_id, line_item_currency_code and billing_period are optional for
-- the toolkit but recommended: they are shown in the report and used by --reconcile.
-- Export whole billing periods so budget totals start on the first day of each month.
SELECT
    DATE(line_item_usage_start_date)  AS line_item_usage_start_date,
    line_item_usage_type,
    line_item_iam_principal,
    SUM(line_item_usage_amount)       AS line_item_usage_amount,
    SUM(line_item_unblended_cost)     AS line_item_unblended_cost,
    SUM(line_item_net_unblended_cost) AS line_item_net_unblended_cost,
    line_item_product_code,
    line_item_line_item_type,
    line_item_usage_account_id,
    line_item_currency_code,
    billing_period
FROM cur_database.curexport
WHERE billing_period IN ('2026-10', '2026-11')
    AND line_item_product_code IN ('AmazonBedrock', 'AmazonBedrockService')
GROUP BY 1, 2, 3, 7, 8, 9, 10, 11
ORDER BY 1, 3

-- Optional check before relying on the filter above: list every product code with spend in
-- the billing period, and pass any additional Amazon Bedrock-related code (for example, a
-- model offer billed through AWS Marketplace) to the toolkit with --extra-product-code
-- after adding it to the IN (...) list above.
-- SELECT line_item_product_code, SUM(line_item_unblended_cost) AS cost
-- FROM cur_database.curexport
-- WHERE billing_period = '2026-11'
-- GROUP BY 1
-- ORDER BY 2 DESC
