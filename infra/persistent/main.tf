data "azurerm_client_config" "current" {}
data "azurerm_subscription" "current" {}

resource "random_string" "suffix" {
  length  = 5
  upper   = false
  special = false
}

locals {
  admin  = coalesce(var.admin_object_id, data.azurerm_client_config.current.object_id)
  suffix = random_string.suffix.result
  tags   = { project = var.prefix, stack = "persistent" }
}

# ---------- Germany West Central: data ----------

resource "azurerm_resource_group" "data" {
  name     = "rg-${var.prefix}-data"
  location = var.data_location
  tags     = local.tags
}

resource "azurerm_storage_account" "lake" {
  name                            = "st${var.prefix}lake${local.suffix}"
  resource_group_name             = azurerm_resource_group.data.name
  location                        = azurerm_resource_group.data.location
  account_tier                    = "Standard"
  account_replication_type        = "LRS"
  account_kind                    = "StorageV2"
  is_hns_enabled                  = true # ADLS Gen2
  min_tls_version                 = "TLS1_2"
  allow_nested_items_to_be_public = false
  shared_access_key_enabled       = false
  blob_properties {
    delete_retention_policy { days = 7 }
    container_delete_retention_policy { days = 7 }
  }
  tags = local.tags
}

resource "azurerm_storage_container" "lake" {
  for_each              = toset(["raw", "unity-catalog", "models"])
  name                  = each.key
  storage_account_id    = azurerm_storage_account.lake.id
  container_access_type = "private"
}

resource "azurerm_role_assignment" "me_lake" {
  scope                = azurerm_storage_account.lake.id
  role_definition_name = "Storage Blob Data Contributor"
  principal_id         = local.admin
}

resource "azurerm_key_vault" "main" {
  name                       = "kv-${var.prefix}-${local.suffix}"
  resource_group_name        = azurerm_resource_group.data.name
  location                   = azurerm_resource_group.data.location
  tenant_id                  = data.azurerm_client_config.current.tenant_id
  sku_name                   = "standard"
  rbac_authorization_enabled = true
  soft_delete_retention_days = 7
  purge_protection_enabled   = false # portfolio project: must be destroyable
  tags                       = local.tags
}

resource "azurerm_role_assignment" "me_kv" {
  scope                = azurerm_key_vault.main.id
  role_definition_name = "Key Vault Secrets Officer"
  principal_id         = local.admin
}

# Databricks: serverless only (ADR 0001), kept across days so MLflow
# experiments and Unity Catalog survive the nightly teardown.
resource "azurerm_databricks_workspace" "main" {
  name                        = "dbw-${var.prefix}"
  resource_group_name         = azurerm_resource_group.data.name
  location                    = azurerm_resource_group.data.location
  sku                         = var.databricks_sku
  managed_resource_group_name = "rg-${var.prefix}-dbw-managed"
  tags                        = local.tags

  custom_parameters {
    # Secure cluster connectivity creates a NAT gateway (~$1.20/day idle).
    # Classic clusters cannot start here anyway (ADR 0001), and serverless
    # compute does not use the workspace network, so no VM ever gets an IP.
    no_public_ip = false
  }
}

# Identity Unity Catalog uses to reach the lake (external location, Day 2).
resource "azurerm_databricks_access_connector" "uc" {
  name                = "dbac-${var.prefix}"
  resource_group_name = azurerm_resource_group.data.name
  location            = azurerm_resource_group.data.location
  identity {
    type = "SystemAssigned"
  }
  tags = local.tags
}

resource "azurerm_role_assignment" "uc_lake" {
  scope                = azurerm_storage_account.lake.id
  role_definition_name = "Storage Blob Data Contributor"
  principal_id         = azurerm_databricks_access_connector.uc.identity[0].principal_id
}

# ---------- Sweden Central: registry next to AKS ----------

resource "azurerm_resource_group" "registry" {
  name     = "rg-${var.prefix}-registry"
  location = var.aks_location
  tags     = local.tags
}

resource "azurerm_container_registry" "main" {
  name                = "acr${var.prefix}${local.suffix}"
  resource_group_name = azurerm_resource_group.registry.name
  location            = azurerm_resource_group.registry.location
  sku                 = "Basic"
  admin_enabled       = false
  tags                = local.tags
}

# ---------- Budget ----------
# Alerts only: a budget never stops spending. The nightly teardown does.

resource "azurerm_consumption_budget_subscription" "main" {
  name            = "budget-${var.prefix}"
  subscription_id = data.azurerm_subscription.current.id
  amount          = var.budget_amount
  time_grain      = "Monthly"

  time_period {
    start_date = var.budget_start
  }

  dynamic "notification" {
    for_each = { actual50 = ["Actual", 50], actual80 = ["Actual", 80], actual100 = ["Actual", 100], forecast100 = ["Forecasted", 100] }
    content {
      enabled        = true
      operator       = "GreaterThanOrEqualTo"
      threshold_type = notification.value[0]
      threshold      = notification.value[1]
      contact_emails = [var.budget_email]
    }
  }
}
