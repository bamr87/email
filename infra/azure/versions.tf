# OpenTofu, as for the rest of the fleet's infrastructure (bamr87/bamr87
# constitution § 32). Terraform runs the same files.
#
# Floors only, no ceilings: `infra/deploy.sh` runs `init -upgrade`, and the
# provider lock file is never committed.
terraform {
  required_version = ">= 1.8.0"

  required_providers {
    azurerm = {
      source  = "hashicorp/azurerm"
      version = ">= 4.0.0"
    }
  }

  # The path comes at init (`-backend-config=path=...`) from infra/deploy.sh:
  # outside the checkout, one state for each provider and environment.
  backend "local" {}
}

# The subscription is never written in the repository: the provider reads it
# from ARM_SUBSCRIPTION_ID, which infra/deploy.sh sets from `az account show`.
# It signs in as whoever is signed in to the az CLI.
provider "azurerm" {
  features {}

  # The three resource providers this module needs (Compute, Network and
  # Consumption) are registered in a subscription that has ever held a VM; the
  # default would try to register dozens more.
  resource_provider_registrations = "none"
}
