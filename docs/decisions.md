# Scope and design decisions

This is a self-directed demonstration build, not a client engagement. The items the brief
says to "confirm before commencement" are decided here.

| Question | Decision | Why |
|---|---|---|
| Environments | Single proof-of-concept environment. GitHub environments `plan` (PRs) and `prod` (approved apply) give the controlled-release flow. | Fits a 3-day timebox; dev/prod split is a module + tfvars change later. |
| Document volume | ~20 PDFs, at least 2 scanned (to exercise OCR). | Bounded cost and processing time; enough to show retrieval quality. |
| Sources | NCI PDQ cancer treatment summaries (US public domain) and NICE cancer guidance; licence recorded per document in Bronze. | Reputable, substantial, clear reuse terms. |
| Region | AWS eu-west-2 (London). | UK data residency story. |
| Embeddings | Databricks-managed embeddings on a Delta Sync Vector Search index (option: Bedrock Titan via a serving endpoint). | Index stays in sync with Gold automatically; fewer moving parts than self-managed vectors. |
| Search / MCP | Custom MCP server on Databricks Apps: `semantic_search`, `keyword_search`, optional `hybrid_search`. | Need exact-match search and consistent citation output, which a custom server controls. |
| Claude auth | OAuth custom connector; server runs as a dedicated least-privilege service principal. | No tokens pasted into Claude; access governed by Unity Catalog grants. |
| CI/CD auth | GitHub OIDC to AWS (two roles) and Databricks workload identity federation. | No long-lived secrets in GitHub. |
| Terraform state | S3 with versioning, encryption and native lockfile. | No DynamoDB needed on Terraform >= 1.10. |

## Known gaps (deliberate, for the PoC)
- The apply role uses AdministratorAccess, restricted by its trust policy to the approved `prod` environment. Scope it down once the resource set is stable.
- One environment only.
