# The half of the host that is the same on every cloud: its name, the labels
# each resource carries, and what the machine does on its first boot. It
# declares no resource and needs no provider; each provider root (../../azure)
# takes these values and declares its own network, address and machine.

terraform {
  required_version = ">= 1.8.0"
}

locals {
  name = "${var.project}-${var.environment}"

  # The four labels every fleet resource carries (bamr87/bamr87 ADR 0018): the
  # join from a cloud resource back to the repository that declared it.
  labels = {
    project      = var.project
    env          = var.environment
    "managed-by" = "opentofu"
    source       = "${var.repository} ${var.root}"
  }
}
