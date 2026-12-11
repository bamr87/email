# The interface every provider root shares (../README.md, "The interface").

variable "environment" {
  description = "Which instance this is: dev or prod. Part of every resource name, and its own state."
  type        = string
  default     = "prod"
}

variable "region" {
  description = "Where everything is created."
  type        = string
  default     = "westus2"
}

variable "size" {
  description = "The machine's size. The server and its image build fit in 1 GiB of memory with swap."
  type        = string
  default     = "Standard_B1s"
}

variable "ssh_public_key" {
  description = "The SSH public key allowed to log in. infra/deploy.sh reads it from the machine it runs on."
  type        = string

  validation {
    condition     = can(regex("^ssh-(ed25519|rsa) [A-Za-z0-9+/=]+$", var.ssh_public_key))
    error_message = "The key is the type and the key of an ssh-ed25519 or ssh-rsa public key, without its comment."
  }
}

variable "ssh_source" {
  description = "The address range allowed to reach SSH, as CIDR. deploy.sh starts the server over SSH, and the inbox is read through an SSH tunnel."
  type        = string

  validation {
    condition     = can(cidrhost(var.ssh_source, 0)) && var.ssh_source != "0.0.0.0/0"
    error_message = "The SSH source is an address range in CIDR form, and never the whole internet."
  }
}

variable "budget_usd" {
  description = "The monthly amount, in US dollars, at which the subscription's owners are warned by email. 0 declares no budget."
  type        = number
  default     = 25
}
