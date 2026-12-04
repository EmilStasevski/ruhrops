variable "location" {
  type    = string
  default = "germanywestcentral"
}

variable "prefix" {
  type    = string
  default = "ruhrops"
}

variable "github_repo" {
  description = "owner/name of the GitHub repository allowed to log in via OIDC"
  type        = string
  default     = "EmilStasevski/ruhrops"
}

variable "github_subject_prefix" {
  description = <<-EOT
    OIDC subject prefix GitHub sends. This repo uses immutable subjects
    (owner and repo IDs), so a renamed or re-created repository with the
    same name cannot log in. See: gh api repos/OWNER/REPO/actions/oidc/customization/sub
  EOT
  type        = string
  default     = "repo:EmilStasevski@144697226/ruhrops@1483655169"
}
