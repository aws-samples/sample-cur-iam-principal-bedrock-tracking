-- Reference totals for: python3 -m cost_governance report --cur <export.csv> --reconcile <this.csv>
-- Run this in Amazon Athena right after examples/athena_bedrock_export.sql, with the SAME
-- billing periods and product codes (including any --extra-product-code values). The
-- toolkit sums the rows it ingested by the same keys and reports every difference, so a
-- filter mismatch, an edited or truncated export file, or a CUR update between the two
-- queries is visible in the report.
--
-- This checks the export path, not the bill itself: compare these totals with Billing and
-- Cost Management (or your invoice) separately if you need invoice-level assurance.
-- Read-only query.
SELECT
    billing_period,
    line_item_usage_account_id,
    line_item_currency_code,
    line_item_line_item_type,
    SUM(line_item_unblended_cost)     AS unblended_cost,
    SUM(line_item_net_unblended_cost) AS net_unblended_cost
FROM cur_database.curexport
WHERE billing_period IN ('2026-10', '2026-11')
    AND line_item_product_code IN ('AmazonBedrock', 'AmazonBedrockService')
GROUP BY 1, 2, 3, 4
ORDER BY 1, 2, 3, 4
