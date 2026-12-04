variable "prefix" {
  type    = string
  default = "ruhrops"
}

variable "data_location" {
  description = "Region for data, Databricks, Key Vault (ADR 0001)"
  type        = string
  default     = "germanywestcentral"
}

variable "aks_location" {
  description = "Region for AKS and its registry (ADR 0001)"
  type        = string
  default     = "swedencentral"
}

variable "databricks_sku" {
  description = "premium (Standard is retired; trial SKU is refused on Free Trial subscriptions)"
  type        = string
  default     = "premium"
}

variable "budget_amount" {
  description = "Monthly budget in the billing currency"
  type        = number
  default     = 30
}

variable "budget_email" {
  description = "Where budget alerts go. Set in budget.auto.tfvars (git-ignored) or TF_VAR_budget_email"
  type        = string
  sensitive   = true
}

variable "budget_start" {
  description = "First day of the budget month, RFC3339"
  type        = string
  default     = "2026-12-01T00:00:00Z"
}

variable "admin_object_id" {
  description = "Entra object ID of the human admin. null = whoever runs Terraform (set it in CI)"
  type        = string
  default     = null
}
