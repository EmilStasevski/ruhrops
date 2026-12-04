terraform {
  required_version = ">= 1.9"
  required_providers {
    azurerm = { source = "hashicorp/azurerm", version = "~> 4.0" }
  }
  backend "azurerm" {
    key = "disposable.tfstate" # rest comes from ../backend.hcl
  }
}

provider "azurerm" {
  features {
    resource_group {
      # AKS add-ons sometimes leave resources behind; do not block teardown.
      prevent_deletion_if_contains_resources = false
    }
  }
  storage_use_azuread = true
}
