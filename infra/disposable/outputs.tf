output "aks_name" { value = azurerm_kubernetes_cluster.main.name }
output "aks_resource_group" { value = azurerm_resource_group.aks.name }
output "oidc_issuer_url" { value = azurerm_kubernetes_cluster.main.oidc_issuer_url }
output "get_credentials" {
  value = "az aks get-credentials -g ${azurerm_resource_group.aks.name} -n ${azurerm_kubernetes_cluster.main.name} --overwrite-existing && kubelogin convert-kubeconfig -l azurecli"
}
