terraform {
  required_version = ">= 1.9"
  required_providers {
    azurerm = { source = "hashicorp/azurerm", version = "~> 4.0" }
    random  = { source = "hashicorp/random", version = "~> 3.6" }
  }
  # Bootstrap keeps local state on purpose: it creates the remote backend.
}

provider "azurerm" {
  features {}
  storage_use_azuread = true
}
