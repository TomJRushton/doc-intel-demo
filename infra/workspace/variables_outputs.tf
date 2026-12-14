variable "region" {
  type    = string
  default = "eu-west-2"
}

variable "project" {
  type    = string
  default = "doc-intel"
}

variable "admin_user_email" {
  type        = string
  description = "Your Databricks login email (GitHub variable ADMIN_USER_EMAIL)"
}

variable "deploy_sp_application_id" {
  type        = string
  description = "Application ID (UUID) of sp-gha-deploy (GitHub variable DATABRICKS_CLIENT_ID)"
}

output "metastore_id" {
  value = data.databricks_current_metastore.this.id
}

output "catalog" {
  value = databricks_catalog.doc_intel.name
}

output "raw_docs_volume_path" {
  value = "/Volumes/${databricks_catalog.doc_intel.name}/${databricks_schema.layer["bronze"].name}/${databricks_volume.raw_docs.name}"
}

variable "mcp_app_sp_client_id" {
  type        = string
  default     = ""
  description = "Application ID of the mcp-doc-intel app's service principal (GitHub variable MCP_APP_SP_CLIENT_ID). Empty = no runtime grants yet."
}
