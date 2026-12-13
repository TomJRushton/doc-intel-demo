# Bootstrap (one-time manual steps)

Everything after this is deployed by GitHub Actions. These steps create the identities
and state storage that the pipelines need, so they can't run in the pipeline themselves.

## 0. Prerequisites
- AWS account with admin access; AWS CLI logged in (`aws sts get-caller-identity` works)
- Databricks account on AWS (free trial via AWS Marketplace is fine) with account-console access
- Terraform >= 1.10, Databricks CLI, GitHub CLI (`gh`)

Run `scripts/check_access.sh` to confirm.

## 1. AWS: state bucket + GitHub OIDC roles
```bash
cd bootstrap
terraform init
terraform apply -var="github_owner=<your-github-username>"
terraform output   # note tf_state_bucket, plan_role_arn, apply_role_arn
```
Bootstrap state is local (`bootstrap/terraform.tfstate`). Keep a copy safe; it is git-ignored.

## 2. Databricks: deployment service principal
In the account console (User management > Service principals):
1. Create service principal `sp-gha-deploy`.
2. Give it the **Account admin** role (needed for workspace/metastore resources).
3. Note its **Application ID** (GUID) and **numeric ID**.

Create the federation policies so GitHub can sign in as it without a secret:
```bash
databricks auth login --host https://accounts.cloud.databricks.com --account-id <ACCOUNT_ID>

for ENV in plan prod; do
databricks account service-principal-federation-policy create <SP_NUMERIC_ID> --json '{
  "oidc_policy": {
    "issuer": "https://token.actions.githubusercontent.com",
    "audiences": ["https://github.com/<your-github-username>"],
    "subject": "repo:<your-github-username>/doc-intel-demo:environment:'"$ENV"'"
  }
}'
done
```

## 3. GitHub: environments and variables
```bash
gh repo create doc-intel-demo --public --source=. --push   # public: free-plan environment reviewers need it

gh api -X PUT repos/<owner>/doc-intel-demo/environments/plan
gh api -X PUT repos/<owner>/doc-intel-demo/environments/prod
```
Then in GitHub > Settings > Environments > **prod**: add yourself (or a second account) as a
**required reviewer**, and restrict deployment branches to `main`.

Repository variables (Settings > Secrets and variables > Actions > Variables) — none are secrets:
| Name | Value |
|---|---|
| TF_STATE_BUCKET | bootstrap output |
| AWS_PLAN_ROLE_ARN | bootstrap output |
| AWS_APPLY_ROLE_ARN | bootstrap output |
| DATABRICKS_ACCOUNT_ID | account console (top-right menu) |
| DATABRICKS_CLIENT_ID | `sp-gha-deploy` Application ID |

Protect `main` with a ruleset: require a pull request (0 approvals when solo) and the `plan` status check.

## 4. Prove the loop
1. Branch, change `deploy_marker` value in `infra/main.tf` to `"v2"`, open a PR.
2. The `plan` job comments the plan on the PR.
3. Approve and merge. The `apply` job waits for approval on the `prod` environment; approve it.
4. Check: `aws ssm get-parameter --name /doc-intel/deploy-marker`.

> Solo tip: GitHub won't let you approve your own PR. Either use a second GitHub account as
> reviewer, or allow admins to bypass PR approval and rely on the `prod` environment approval
> as the controlled-release gate. Say which one you chose in the demo.
