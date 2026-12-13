# Document intelligence on AWS + Databricks

End-to-end demo: public cancer-treatment PDFs → Bronze / Silver / Gold in Unity Catalog →
chunked, embedded and indexed in Vector Search → exposed as MCP search tools → queried by
Claude with page-level citations. All infrastructure and code deployed from GitHub Actions.

## Layout
```
bootstrap/        one-time manual Terraform: state bucket + GitHub OIDC roles
infra/            main Terraform stack (deployed by Actions only)
bundles/          Databricks Asset Bundle: ingestion/processing jobs
src/bronze|silver|gold/   job code
mcp_server/       MCP server (Databricks App)
docs/             decisions, bootstrap, architecture, runbook
.github/workflows CI/CD
```

## Start here
1. `docs/decisions.md` — scope and design choices
2. `docs/bootstrap.md` — one-time setup
3. Open a PR against `infra/` to see plan → approve → apply

## Deployment model
- PR → `plan` environment → read-only AWS role → plan posted to PR
- Merge to `main` → `prod` environment (reviewer approval) → apply role → `terraform apply`
- No stored secrets: GitHub OIDC for AWS, workload identity federation for Databricks
