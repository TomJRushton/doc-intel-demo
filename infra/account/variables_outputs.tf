variable "region" {
  type    = string
  default = "eu-west-2"
}

variable "project" {
  type    = string
  default = "doc-intel"
}

variable "databricks_account_id" {
  type        = string
  description = "Databricks account ID (GitHub variable DATABRICKS_ACCOUNT_ID)"
}

variable "admin_user_email" {
  type        = string
  description = "Your Databricks login email, made workspace admin (GitHub variable ADMIN_USER_EMAIL)"
}

variable "deploy_sp_application_id" {
  type        = string
  description = "Application ID (UUID) of sp-gha-deploy (GitHub variable DATABRICKS_CLIENT_ID)"
}

output "workspace_url" {
  value = databricks_mws_workspaces.this.workspace_url
}

output "workspace_id" {
  value = databricks_mws_workspaces.this.workspace_id
}

output "claude_mcp_client_id" {
  description = "OAuth client ID to paste into Claude's custom connector"
  value       = databricks_custom_app_integration.claude_mcp.client_id
}
