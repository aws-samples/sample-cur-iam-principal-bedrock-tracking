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

---

## Assumptions

1. All resources are deployed within a single AWS account
2. Users authenticate via IAM (IAM users, roles, or AWS IAM Identity Center)
3. The Amazon S3 bucket is not shared with external accounts
4. This is sample code for educational purposes — production deployments require additional controls based on organizational requirements
