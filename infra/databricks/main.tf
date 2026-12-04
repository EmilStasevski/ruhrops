# Unity Catalog objects and workspace identities. Lifetime: whole project
# (like the persistent stack); needs the workspace from infra/persistent.

locals {
  backend = file("${path.module}/../backend.hcl")
  state = {
    resource_group_name  = regex("resource_group_name\\s*=\\s*\"([^\"]+)\"", local.backend)[0]
    storage_account_name = regex("storage_account_name\\s*=\\s*\"([^\"]+)\"", local.backend)[0]
    container_name       = regex("container_name\\s*=\\s*\"([^\"]+)\"", local.backend)[0]
  }
  p        = data.terraform_remote_state.persistent.outputs
  uc_root  = "abfss://unity-catalog@${local.p.lake_account}.dfs.core.windows.net"
  ci_appid = data.azurerm_user_assigned_identity.github.client_id
}

data "terraform_remote_state" "persistent" {
  backend = "azurerm"
  config = merge(local.state, {
    key              = "persistent.tfstate"
    use_azuread_auth = true
  })
}

data "azurerm_user_assigned_identity" "github" {
  name                = "id-${var.prefix}-github"
  resource_group_name = local.state.resource_group_name
}

# ---------- Identities ----------

# The GitHub Actions managed identity, so CI can deploy bundles via OIDC.
resource "databricks_service_principal" "ci" {
  application_id = local.ci_appid
  display_name   = "id-${var.prefix}-github" # Databricks syncs the Entra name
}

data "databricks_group" "admins" {
  display_name = "admins"
}

resource "databricks_group_member" "ci_admin" {
  group_id  = data.databricks_group.admins.id
  member_id = databricks_service_principal.ci.id
}

# ---------- Storage: our ADLS lake, reached through the access connector ----------

resource "databricks_storage_credential" "lake" {
  name = "${var.prefix}-lake"
  azure_managed_identity {
    access_connector_id = local.p.uc_access_connector_id
  }
  comment = "Access connector dbac-${var.prefix} (Storage Blob Data Contributor on the lake)"
}

resource "databricks_external_location" "uc" {
  name            = "${var.prefix}-uc"
  url             = local.uc_root
  credential_name = databricks_storage_credential.lake.name
  comment         = "Managed storage for the ${var.catalog} catalog"
}

resource "databricks_catalog" "main" {
  name         = var.catalog
  storage_root = "${local.uc_root}/catalogs/${var.catalog}"
  comment      = "RuhrOps: SMARD data, evaluation results, models"
  depends_on   = [databricks_external_location.uc]
}

resource "databricks_schema" "smard" {
  catalog_name = databricks_catalog.main.name
  name         = "smard"
  comment      = "Lakeflow pipeline: bronze, silver, gold"
}

resource "databricks_schema" "ml" {
  catalog_name = databricks_catalog.main.name
  name         = "ml"
  comment      = "Evaluation sets, results, registered models"
}

resource "databricks_volume" "raw" {
  catalog_name = databricks_catalog.main.name
  schema_name  = databricks_schema.smard.name
  name         = "raw"
  volume_type  = "MANAGED"
  comment      = "Untouched SMARD weekly JSON files"
}

resource "databricks_grants" "catalog" {
  catalog = databricks_catalog.main.name
  grant {
    principal  = local.ci_appid
    privileges = ["ALL_PRIVILEGES", "MANAGE"]
  }
  grant {
    principal  = "account users"
    privileges = ["USE_CATALOG", "USE_SCHEMA", "SELECT"]
  }
  depends_on = [databricks_group_member.ci_admin]
}

# CI runs this stack as github-ci: it must be able to read (and manage) the
# metastore-level objects that a human created on the first apply.
resource "databricks_grants" "credential" {
  storage_credential = databricks_storage_credential.lake.id
  grant {
    principal  = local.ci_appid
    privileges = ["ALL_PRIVILEGES", "MANAGE"]
  }
  depends_on = [databricks_group_member.ci_admin]
}

resource "databricks_grants" "external_location" {
  external_location = databricks_external_location.uc.id
  grant {
    principal  = local.ci_appid
    privileges = ["ALL_PRIVILEGES", "MANAGE"]
  }
  depends_on = [databricks_group_member.ci_admin]
}
