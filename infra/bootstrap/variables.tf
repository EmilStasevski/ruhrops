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
