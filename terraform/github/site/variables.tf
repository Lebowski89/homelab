variable "github_token" {
  description = "Fine-grained GitHub token scoped to the website repository."
  type        = string
  sensitive   = true

  validation {
    condition     = length(trimspace(var.github_token)) > 0
    error_message = "github_token must not be empty."
  }
}

variable "github_owner" {
  description = "GitHub owner/user/org for the website repository."
  type        = string

  validation {
    condition     = length(trimspace(var.github_owner)) > 0
    error_message = "github_owner must not be empty."
  }
}

variable "repository_name" {
  description = "Existing website repository to manage."
  type        = string

  validation {
    condition     = length(trimspace(var.repository_name)) > 0
    error_message = "repository_name must not be empty."
  }
}

variable "repository_description" {
  description = "Repository description. Match the existing GitHub description before applying to avoid unnecessary changes."
  type        = string
}

variable "repository_visibility" {
  description = "Repository visibility."
  type        = string
  default     = "private"

  validation {
    condition     = contains(["public", "private"], var.repository_visibility)
    error_message = "repository_visibility must be public or private."
  }
}

variable "default_branch" {
  description = "Default branch targeted by the optional branch ruleset."
  type        = string
  default     = "main"
}

variable "has_issues" {
  description = "Enable repository issues."
  type        = bool
  default     = true
}

variable "has_projects" {
  description = "Enable repository projects."
  type        = bool
  default     = false
}

variable "has_wiki" {
  description = "Enable repository wiki."
  type        = bool
  default     = false
}

variable "has_discussions" {
  description = "Enable repository discussions."
  type        = bool
  default     = false
}

variable "enable_branch_protection" {
  description = "Manage the default-branch ruleset. Private repository rulesets require a GitHub plan that supports them; keep false when the current plan does not, to avoid paid features or failed applies."
  type        = bool
  default     = false
}
