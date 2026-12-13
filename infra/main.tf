# Main infrastructure stack — deployed ONLY by GitHub Actions.
# Tonight: providers + remote state only, so the first PR proves the plan/approve/apply loop.
# Monday: add VPC, cross-account IAM, root bucket, workspace, Unity Catalog, bronze/silver/gold.

terraform {
  required_version = ">= 1.10"
  required_providers {
    aws        = { source = "hashicorp/aws", version = "~> 5.0" }
    databricks = { source = "databricks/databricks", version = "~> 1.0" }
  }

  backend "s3" {
    # bucket is passed at init time: terraform init -backend-config="bucket=<tf_state_bucket>"
    key          = "infra/terraform.tfstate"
    region       = "eu-west-2"
    encrypt      = true
    use_lockfile = true # S3-native locking, no DynamoDB table needed
  }
}

provider "aws" {
  region = var.region
  default_tags { tags = { project = var.project, managed_by = "terraform" } }
}

# Account-level provider. Auth comes from environment variables set by GitHub Actions
# (DATABRICKS_AUTH_TYPE=github-oidc, DATABRICKS_CLIENT_ID, DATABRICKS_ACCOUNT_ID) — no secrets.
provider "databricks" {
  alias      = "account"
  host       = "https://accounts.cloud.databricks.com"
  account_id = var.databricks_account_id
}

variable "region" {
  type    = string
  default = "eu-west-2"
}

variable "project" {
  type    = string
  default = "doc-intel"
}

variable "databricks_account_id" {
  type = string
}

# Smoke-test resource for the first approved PR: proves apply works end to end.
resource "aws_ssm_parameter" "deploy_marker" {
  name  = "/${var.project}/deploy-marker"
  type  = "String"
  value = "v3"
}
