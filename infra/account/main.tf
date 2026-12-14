# Stack 1 — Databricks SERVERLESS workspace (account-level).
# Serverless: Databricks runs compute in its own account, so no VPC, cross-account role or root bucket
# is needed in ours. Databricks recommends serverless workspaces for new deployments.
# (Classic attempt was abandoned: credential validation was blocked by this AWS organisation's guardrails.)
# Deployed only by GitHub Actions.

terraform {
  required_version = ">= 1.10"
  required_providers {
    aws        = { source = "hashicorp/aws", version = "~> 5.0" }
    databricks = { source = "databricks/databricks", version = "~> 1.0" }
    time       = { source = "hashicorp/time", version = "~> 0.11" } # kept so Terraform can clean up the old time_sleep
  }
  backend "s3" {
    key          = "infra/terraform.tfstate"
    region       = "eu-west-2"
    encrypt      = true
    use_lockfile = true
  }
}

provider "aws" {
  region = var.region
  default_tags { tags = { project = var.project, managed_by = "terraform", stack = "account" } }
}

provider "databricks" {
  alias      = "mws"
  host       = "https://accounts.cloud.databricks.com"
  account_id = var.databricks_account_id
}

locals {
  prefix = var.project
}

# ---------------- Deploy marker (from Sunday's pipeline test) ----------------
resource "aws_ssm_parameter" "deploy_marker" {
  name  = "/${var.project}/deploy-marker"
  type  = "String"
  value = "v3"
}

# ---------------- Serverless workspace ----------------
resource "databricks_mws_workspaces" "this" {
  provider       = databricks.mws
  account_id     = var.databricks_account_id
  workspace_name = local.prefix
  aws_region     = var.region
  compute_mode   = "SERVERLESS"
}

# ---------------- Workspace admins: you + the deploy service principal ----------------
data "databricks_user" "admin" {
  provider  = databricks.mws
  user_name = var.admin_user_email
}

data "databricks_service_principal" "deploy" {
  provider       = databricks.mws
  application_id = var.deploy_sp_application_id
}

resource "databricks_mws_permission_assignment" "admin_user" {
  provider     = databricks.mws
  workspace_id = databricks_mws_workspaces.this.workspace_id
  principal_id = data.databricks_user.admin.id
  permissions  = ["ADMIN"]
}

resource "databricks_mws_permission_assignment" "deploy_sp" {
  provider     = databricks.mws
  workspace_id = databricks_mws_workspaces.this.workspace_id
  principal_id = data.databricks_service_principal.deploy.id
  permissions  = ["ADMIN"]
}

# ---------------- OAuth connection Claude uses to sign in to the MCP app ----------------
# Public client (no secret): users sign in with their own Databricks identity; access to the
# MCP app itself is then gated by CAN USE on the app.
resource "databricks_custom_app_integration" "claude_mcp" {
  provider      = databricks.mws
  name          = "${local.prefix}-claude-mcp"
  confidential  = false
  redirect_urls = ["https://claude.ai/api/mcp/auth_callback", "https://claude.com/api/mcp/auth_callback"]
  scopes        = ["all-apis", "offline_access"]
  token_access_policy {
    access_token_ttl_in_minutes  = 60
    refresh_token_ttl_in_minutes = 10080
  }
}
