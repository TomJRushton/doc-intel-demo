variable "region" {
  type    = string
  default = "eu-west-2" # London
}

variable "project" {
  type    = string
  default = "doc-intel"
}

variable "github_owner" {
  type        = string
  description = "GitHub user or org that owns the repo"
}

variable "github_repo" {
  type    = string
  default = "doc-intel-demo"
}

output "tf_state_bucket" { value = aws_s3_bucket.tf_state.bucket }
output "plan_role_arn" { value = aws_iam_role.plan.arn }
output "apply_role_arn" { value = aws_iam_role.apply.arn }

variable "github_sub_prefix" {
  type        = string
  description = "OIDC sub prefix GitHub sends (immutable format), e.g. repo:owner@id/repo@id"
}
