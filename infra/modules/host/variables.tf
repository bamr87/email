# The interface every provider root shares (README.md, "The interface").

variable "project" {
  description = "The workload's name: the `project` label and the stem of every resource name."
  type        = string
  default     = "email"
}

variable "environment" {
  description = "Which instance this is: the `env` label, and part of every resource name."
  type        = string

  validation {
    condition     = contains(["dev", "prod"], var.environment)
    error_message = "The environment is dev or prod."
  }
}

variable "repository" {
  description = "The repository that declares these resources, as owner/name: the start of the `source` label."
  type        = string
  default     = "bamr87/email"
}

variable "root" {
  description = "The root module that declares these resources, as a path in the repository: the end of the `source` label."
  type        = string
}
