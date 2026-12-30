variable "cloudflare_api_token" {
  description = "Cloudflare API token scoped to the website zone and account."
  type        = string
  sensitive   = true

  validation {
    condition     = length(trimspace(var.cloudflare_api_token)) > 0
    error_message = "cloudflare_api_token must not be empty."
  }
}

variable "cloudflare_account_id" {
  description = "Cloudflare account ID that owns the website zone and Worker."
  type        = string

  validation {
    condition     = length(trimspace(var.cloudflare_account_id)) > 0
    error_message = "cloudflare_account_id must not be empty."
  }
}

variable "cloudflare_zone_id" {
  description = "Existing Cloudflare zone ID for the website domain."
  type        = string

  validation {
    condition     = length(trimspace(var.cloudflare_zone_id)) > 0
    error_message = "cloudflare_zone_id must not be empty."
  }
}

variable "domain_name" {
  description = "Canonical apex domain served by the Cloudflare Worker."
  type        = string

  validation {
    condition     = length(trimspace(var.domain_name)) > 0
    error_message = "domain_name must not be empty."
  }
}

variable "worker_name" {
  description = "Name of the Cloudflare Worker deployed by Wrangler from the separate website repository."
  type        = string

  validation {
    condition     = length(trimspace(var.worker_name)) > 0
    error_message = "worker_name must not be empty."
  }
}
