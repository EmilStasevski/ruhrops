terraform {
  required_version = ">= 1.9"
  required_providers {
    azurerm    = { source = "hashicorp/azurerm", version = "~> 4.0" }
    databricks = { source = "databricks/databricks", version = "~> 1.90" }
  }
  backend "azurerm" {
    key = "databricks.tfstate" # rest comes from ../backend.hcl
  }
}

provider "azurerm" {
  features {}
  storage_use_azuread = true
}

# Auth comes from the environment: azure-cli locally,
# DATABRICKS_AUTH_TYPE=github-oidc-azure in CI.
provider "databricks" {
  host                        = data.terraform_remote_state.persistent.outputs.databricks_host
  azure_workspace_resource_id = data.terraform_remote_state.persistent.outputs.databricks_workspace_id
}
