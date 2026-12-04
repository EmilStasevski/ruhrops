variable "prefix" {
  type    = string
  default = "ruhrops"
}

variable "aks_location" {
  description = "ADR 0001: Germany West Central offers no small VM sizes to this subscription"
  type        = string
  default     = "swedencentral"
}

variable "node_size" {
  type    = string
  default = "Standard_B2s_v2"
}

variable "node_count" {
  description = "Quota is 4 vCPUs per region: 2 x B2s_v2"
  type        = number
  default     = 2
}

variable "kubernetes_version" {
  description = "null = AKS default"
  type        = string
  default     = null
}

variable "cluster_admin_object_ids" {
  description = "Extra Entra object IDs that get cluster admin (the CI identity is added automatically)"
  type        = list(string)
  default     = []
}

variable "admin_object_id" {
  description = "Entra object ID of the human admin. null = whoever runs Terraform (set it in CI)"
  type        = string
  default     = null
}
