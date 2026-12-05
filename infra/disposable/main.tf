data "azurerm_client_config" "current" {}

# Read the persistent stack's outputs from the same state account.
locals {
  backend = file("${path.module}/../backend.hcl")
  state = {
    resource_group_name  = regex("resource_group_name\\s*=\\s*\"([^\"]+)\"", local.backend)[0]
    storage_account_name = regex("storage_account_name\\s*=\\s*\"([^\"]+)\"", local.backend)[0]
    container_name       = regex("container_name\\s*=\\s*\"([^\"]+)\"", local.backend)[0]
  }
  tags = { project = var.prefix, stack = "disposable" }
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

resource "azurerm_resource_group" "aks" {
  name     = "rg-${var.prefix}-aks"
  location = var.aks_location
  tags     = local.tags
}

resource "azurerm_virtual_network" "aks" {
  name                = "vnet-${var.prefix}-aks"
  resource_group_name = azurerm_resource_group.aks.name
  location            = azurerm_resource_group.aks.location
  address_space       = ["10.20.0.0/16"]
  tags                = local.tags
}

resource "azurerm_subnet" "nodes" {
  name                 = "snet-nodes"
  resource_group_name  = azurerm_resource_group.aks.name
  virtual_network_name = azurerm_virtual_network.aks.name
  address_prefixes     = ["10.20.0.0/22"]
}

resource "azurerm_kubernetes_cluster" "main" {
  name                = "aks-${var.prefix}"
  resource_group_name = azurerm_resource_group.aks.name
  location            = azurerm_resource_group.aks.location
  dns_prefix          = var.prefix
  node_resource_group = "rg-${var.prefix}-aks-nodes"
  kubernetes_version  = var.kubernetes_version
  sku_tier            = "Free"

  oidc_issuer_enabled       = true
  workload_identity_enabled = true

  # Entra ID login with Azure RBAC; no static admin kubeconfig.
  local_account_disabled = true
  azure_active_directory_role_based_access_control {
    tenant_id          = data.azurerm_client_config.current.tenant_id
    azure_rbac_enabled = true
  }

  default_node_pool {
    name                         = "system"
    vm_size                      = var.node_size
    node_count                   = var.node_count
    vnet_subnet_id               = azurerm_subnet.nodes.id
    os_disk_size_gb              = 32
    os_disk_type                 = "Managed"
    only_critical_addons_enabled = false
    # No node upgrades: the cluster is rebuilt daily, and quota leaves no
    # room for a surge node.
  }

  identity {
    type = "SystemAssigned"
  }

  # Secrets Store CSI driver: pods mount Key Vault secrets via workload identity.
  key_vault_secrets_provider {
    secret_rotation_enabled = true
  }

  network_profile {
    network_plugin      = "azure"
    network_plugin_mode = "overlay"
    network_data_plane  = "cilium"
    network_policy      = "cilium"
    pod_cidr            = "10.244.0.0/16"
    service_cidr        = "10.21.0.0/16"
    dns_service_ip      = "10.21.0.10"
    load_balancer_sku   = "standard"
  }

  tags = local.tags
}

# Nodes pull images from the persistent registry.
resource "azurerm_role_assignment" "kubelet_acr" {
  scope                            = data.terraform_remote_state.persistent.outputs.acr_id
  role_definition_name             = "AcrPull"
  principal_id                     = azurerm_kubernetes_cluster.main.kubelet_identity[0].object_id
  skip_service_principal_aad_check = true
}

# Cluster admin for whoever applies (you locally, or CI) plus the CI identity.
resource "azurerm_role_assignment" "cluster_admin" {
  for_each = toset(distinct(concat(
    [coalesce(var.admin_object_id, data.azurerm_client_config.current.object_id), data.azurerm_user_assigned_identity.github.principal_id],
    var.cluster_admin_object_ids
  )))
  scope                = azurerm_kubernetes_cluster.main.id
  role_definition_name = "Azure Kubernetes Service RBAC Cluster Admin"
  principal_id         = each.value
}

# ---- Tailscale egress: the one pod that joins the tailnet (ADR 0003) -------
# The identity and its Key Vault access are persistent (stable client ID in
# Git); only the trust in this cluster's OIDC issuer is created per cluster.
resource "azurerm_federated_identity_credential" "tailscale" {
  name                = "aks-tailscale"
  resource_group_name = data.terraform_remote_state.persistent.outputs.data_resource_group
  parent_id           = data.terraform_remote_state.persistent.outputs.tailscale_identity_id
  audience            = ["api://AzureADTokenExchange"]
  issuer              = azurerm_kubernetes_cluster.main.oidc_issuer_url
  subject             = "system:serviceaccount:tailscale:tailscale"
}

resource "azurerm_federated_identity_credential" "api" {
  name                = "aks-api"
  resource_group_name = data.terraform_remote_state.persistent.outputs.data_resource_group
  parent_id           = data.terraform_remote_state.persistent.outputs.api_identity_id
  audience            = ["api://AzureADTokenExchange"]
  issuer              = azurerm_kubernetes_cluster.main.oidc_issuer_url
  subject             = "system:serviceaccount:ruhrops:api"
}
