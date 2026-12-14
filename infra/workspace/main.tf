# Stack 2 — Unity Catalog storage, catalog, Bronze/Silver/Gold schemas, raw_docs volume.
# Workspace-level provider: host comes from DATABRICKS_HOST (set by the workflow), auth via GitHub OIDC.

terraform {
  required_version = ">= 1.10"
  required_providers {
    aws        = { source = "hashicorp/aws", version = "~> 5.0" }
    databricks = { source = "databricks/databricks", version = "~> 1.0" }
    time       = { source = "hashicorp/time", version = "~> 0.11" }
  }
  backend "s3" {
    key          = "infra-workspace/terraform.tfstate"
    region       = "eu-west-2"
    encrypt      = true
    use_lockfile = true
  }
}

provider "aws" {
  region = var.region
  default_tags { tags = { project = var.project, managed_by = "terraform", stack = "workspace" } }
}

provider "databricks" {}

data "aws_caller_identity" "current" {}

# Fails the plan early with a clear error if the workspace has no Unity Catalog metastore.
data "databricks_current_metastore" "this" {}

locals {
  prefix       = var.project
  account_id   = data.aws_caller_identity.current.account_id
  uc_role_name = "${local.prefix}-uc-access"
  uc_role_arn  = "arn:aws:iam::${local.account_id}:role/${local.uc_role_name}"
  layers       = toset(["bronze", "silver", "gold"])
}

# ---------------- S3 bucket that holds the catalog's managed tables and volumes ----------------
resource "aws_s3_bucket" "uc" {
  bucket        = "${local.prefix}-uc-${local.account_id}"
  force_destroy = true
}

resource "aws_s3_bucket_server_side_encryption_configuration" "uc" {
  bucket = aws_s3_bucket.uc.id
  rule {
    apply_server_side_encryption_by_default { sse_algorithm = "AES256" }
  }
}

resource "aws_s3_bucket_public_access_block" "uc" {
  bucket                  = aws_s3_bucket.uc.id
  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

# ---------------- Storage credential + IAM role Unity Catalog assumes to reach the bucket ----------------
resource "databricks_storage_credential" "uc" {
  name = "${local.prefix}-uc-credential"
  aws_iam_role {
    role_arn = local.uc_role_arn
  }
  comment = "Managed by Terraform"
}

data "databricks_aws_unity_catalog_assume_role_policy" "uc" {
  aws_account_id = local.account_id
  role_name      = local.uc_role_name
  external_id    = databricks_storage_credential.uc.aws_iam_role[0].external_id
}

data "databricks_aws_unity_catalog_policy" "uc" {
  aws_account_id = local.account_id
  bucket_name    = aws_s3_bucket.uc.id
  role_name      = local.uc_role_name
}

resource "aws_iam_policy" "uc" {
  name   = "${local.prefix}-uc-access-policy"
  policy = data.databricks_aws_unity_catalog_policy.uc.json
}

resource "aws_iam_role" "uc" {
  name               = local.uc_role_name
  assume_role_policy = data.databricks_aws_unity_catalog_assume_role_policy.uc.json
}

resource "aws_iam_role_policy_attachment" "uc" {
  role       = aws_iam_role.uc.name
  policy_arn = aws_iam_policy.uc.arn
}

resource "time_sleep" "uc_iam_propagation" {
  depends_on      = [aws_iam_role_policy_attachment.uc]
  create_duration = "30s"
}

resource "databricks_external_location" "uc" {
  name            = "${local.prefix}-uc-location"
  url             = "s3://${aws_s3_bucket.uc.id}/"
  credential_name = databricks_storage_credential.uc.id
  comment         = "Managed by Terraform"
  depends_on      = [time_sleep.uc_iam_propagation]
}

# ---------------- Catalog, schemas, volume ----------------
resource "databricks_catalog" "doc_intel" {
  name          = "doc_intel"
  storage_root  = "s3://${aws_s3_bucket.uc.id}/doc_intel"
  comment       = "Document intelligence demo: Bronze/Silver/Gold"
  force_destroy = true
  depends_on    = [databricks_external_location.uc]
}

resource "databricks_schema" "layer" {
  for_each      = local.layers
  catalog_name  = databricks_catalog.doc_intel.name
  name          = each.key
  comment       = "${title(each.key)} layer"
  force_destroy = true
}

resource "databricks_volume" "raw_docs" {
  name         = "raw_docs"
  catalog_name = databricks_catalog.doc_intel.name
  schema_name  = databricks_schema.layer["bronze"].name
  volume_type  = "MANAGED"
  comment      = "Original source PDFs"
}

# ---------------- Grants (narrow runtime grants are added on Wednesday) ----------------
resource "databricks_grants" "catalog" {
  catalog = databricks_catalog.doc_intel.name
  grant {
    principal  = var.admin_user_email
    privileges = ["ALL_PRIVILEGES"]
  }
  grant {
    principal  = var.deploy_sp_application_id
    privileges = ["ALL_PRIVILEGES"]
  }
  # MCP app runtime identity: may enter the catalog, nothing more at this level.
  dynamic "grant" {
    for_each = var.mcp_app_sp_client_id == "" ? [] : [var.mcp_app_sp_client_id]
    content {
      principal  = grant.value
      privileges = ["USE_CATALOG"]
    }
  }
}

# Least-privilege runtime identity for the MCP app: read-only on gold (the chunks table and its
# vector index). No grants on bronze or silver, so the app cannot see raw documents or parsing data.
resource "databricks_grants" "gold_mcp_read" {
  count  = var.mcp_app_sp_client_id == "" ? 0 : 1
  schema = "${databricks_catalog.doc_intel.name}.${databricks_schema.layer["gold"].name}"
  grant {
    principal  = var.mcp_app_sp_client_id
    privileges = ["USE_SCHEMA", "SELECT"]
  }
}
