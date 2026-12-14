# Stack 1 — AWS networking + Databricks workspace (account-level).
# Deployed only by GitHub Actions. State key reuses the old infra/ key so the deploy marker carries over.

terraform {
  required_version = ">= 1.10"
  required_providers {
    aws        = { source = "hashicorp/aws", version = "~> 5.0" }
    databricks = { source = "databricks/databricks", version = "~> 1.0" }
    time       = { source = "hashicorp/time", version = "~> 0.11" }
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

data "aws_caller_identity" "current" {}
data "aws_availability_zones" "available" { state = "available" }

locals {
  prefix     = var.project
  account_id = data.aws_caller_identity.current.account_id
  cidr       = "10.4.0.0/16"
}

# ---------------- Deploy marker (from Sunday's pipeline test) ----------------
resource "aws_ssm_parameter" "deploy_marker" {
  name  = "/${var.project}/deploy-marker"
  type  = "String"
  value = "v3"
}

# ---------------- Networking: customer-managed VPC ----------------
module "vpc" {
  source  = "terraform-aws-modules/vpc/aws"
  version = "~> 5.0"

  name = "${local.prefix}-vpc"
  cidr = local.cidr
  azs  = slice(data.aws_availability_zones.available.names, 0, 2)

  enable_dns_hostnames = true
  enable_nat_gateway   = true
  single_nat_gateway   = true # one NAT keeps cost down for a PoC
  create_igw           = true

  public_subnets  = [cidrsubnet(local.cidr, 3, 0)]
  private_subnets = [cidrsubnet(local.cidr, 3, 1), cidrsubnet(local.cidr, 3, 2)]

  manage_default_security_group = true
  default_security_group_name   = "${local.prefix}-sg"
  default_security_group_egress = [{ cidr_blocks = "0.0.0.0/0" }]
  default_security_group_ingress = [{
    description = "Allow all internal TCP and UDP between cluster nodes"
    self        = true
  }]
}

module "vpc_endpoints" {
  source  = "terraform-aws-modules/vpc/aws//modules/vpc-endpoints"
  version = "~> 5.0"

  vpc_id             = module.vpc.vpc_id
  security_group_ids = [module.vpc.default_security_group_id]

  endpoints = {
    s3 = {
      service         = "s3"
      service_type    = "Gateway"
      route_table_ids = flatten([module.vpc.private_route_table_ids, module.vpc.public_route_table_ids])
      tags            = { Name = "${local.prefix}-s3-endpoint" }
    }
  }
}

# ---------------- Cross-account role: lets Databricks launch compute in this account ----------------
data "databricks_aws_assume_role_policy" "this" {
  provider    = databricks.mws
  external_id = var.databricks_account_id
}

data "databricks_aws_crossaccount_policy" "this" {
  provider    = databricks.mws
  policy_type = "customer" # customer-managed VPC
}

resource "aws_iam_role" "cross_account" {
  name               = "${local.prefix}-crossaccount"
  assume_role_policy = data.databricks_aws_assume_role_policy.this.json
}

resource "aws_iam_role_policy" "cross_account" {
  name   = "${local.prefix}-crossaccount-policy"
  role   = aws_iam_role.cross_account.id
  policy = data.databricks_aws_crossaccount_policy.this.json
}

resource "time_sleep" "iam_propagation" {
  depends_on      = [aws_iam_role_policy.cross_account]
  create_duration = "20s"
}

resource "databricks_mws_credentials" "this" {
  provider         = databricks.mws
  credentials_name = "${local.prefix}-creds"
  role_arn         = aws_iam_role.cross_account.arn
  depends_on       = [time_sleep.iam_propagation]
}

# ---------------- Root bucket: workspace system storage ----------------
resource "aws_s3_bucket" "root" {
  bucket        = "${local.prefix}-root-${local.account_id}"
  force_destroy = true
}

resource "aws_s3_bucket_server_side_encryption_configuration" "root" {
  bucket = aws_s3_bucket.root.id
  rule {
    apply_server_side_encryption_by_default { sse_algorithm = "AES256" }
  }
}

resource "aws_s3_bucket_public_access_block" "root" {
  bucket                  = aws_s3_bucket.root.id
  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

data "databricks_aws_bucket_policy" "root" {
  provider = databricks.mws
  bucket   = aws_s3_bucket.root.bucket
}

resource "aws_s3_bucket_policy" "root" {
  bucket     = aws_s3_bucket.root.id
  policy     = data.databricks_aws_bucket_policy.root.json
  depends_on = [aws_s3_bucket_public_access_block.root]
}

resource "databricks_mws_storage_configurations" "this" {
  provider                   = databricks.mws
  account_id                 = var.databricks_account_id
  storage_configuration_name = "${local.prefix}-storage"
  bucket_name                = aws_s3_bucket.root.bucket
}

# ---------------- Network registration + workspace ----------------
resource "databricks_mws_networks" "this" {
  provider           = databricks.mws
  account_id         = var.databricks_account_id
  network_name       = "${local.prefix}-network"
  vpc_id             = module.vpc.vpc_id
  subnet_ids         = module.vpc.private_subnets
  security_group_ids = [module.vpc.default_security_group_id]
}

resource "databricks_mws_workspaces" "this" {
  provider                 = databricks.mws
  account_id               = var.databricks_account_id
  workspace_name           = local.prefix
  aws_region               = var.region
  credentials_id           = databricks_mws_credentials.this.credentials_id
  storage_configuration_id = databricks_mws_storage_configurations.this.storage_configuration_id
  network_id               = databricks_mws_networks.this.network_id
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
