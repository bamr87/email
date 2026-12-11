# The email server's host on Azure: one small Linux machine that other mail
# servers reach on port 25, and nothing else public (../README.md).
#
# Planned and applied with ../deploy.sh, which plans by default. CI only
# checks the format and validates this module; it holds no Azure credential.

module "host" {
  source      = "../modules/host"
  environment = var.environment
  root        = "infra/azure"
}

locals {
  name = module.host.name
  tags = module.host.labels
}

# One group that holds only this host, so removing it ends every cost.
resource "azurerm_resource_group" "host" {
  name     = "rg-${local.name}"
  location = var.region
  tags     = local.tags
}

resource "azurerm_virtual_network" "host" {
  name                = "vnet-${local.name}"
  resource_group_name = azurerm_resource_group.host.name
  location            = azurerm_resource_group.host.location
  address_space       = ["10.25.0.0/24"]
  tags                = local.tags
}

resource "azurerm_subnet" "host" {
  name                 = "host"
  resource_group_name  = azurerm_resource_group.host.name
  virtual_network_name = azurerm_virtual_network.host.name
  address_prefixes     = ["10.25.0.0/24"]
}

resource "azurerm_network_security_group" "host" {
  name                = "nsg-${local.name}"
  resource_group_name = azurerm_resource_group.host.name
  location            = azurerm_resource_group.host.location
  tags                = local.tags

  # Mail servers connect here. This is the only port the internet reaches.
  security_rule {
    name                       = "smtp-from-internet"
    description                = "Other mail servers deliver to the internet door."
    priority                   = 100
    direction                  = "Inbound"
    access                     = "Allow"
    protocol                   = "Tcp"
    source_address_prefix      = "Internet"
    source_port_range          = "*"
    destination_address_prefix = "*"
    destination_port_range     = "25"
  }

  # The API, MCP and the web inbox have no authentication and stay on the
  # machine's loopback. They are read through an SSH tunnel, from this range.
  security_rule {
    name                       = "ssh-from-operator"
    description                = "SSH, and the tunnel to the inbox, from the operator only."
    priority                   = 110
    direction                  = "Inbound"
    access                     = "Allow"
    protocol                   = "Tcp"
    source_address_prefix      = var.ssh_source
    source_port_range          = "*"
    destination_address_prefix = "*"
    destination_port_range     = "22"
  }
}

resource "azurerm_subnet_network_security_group_association" "host" {
  subnet_id                 = azurerm_subnet.host.id
  network_security_group_id = azurerm_network_security_group.host.id
}

# Static, because the domain's DNS records name it.
resource "azurerm_public_ip" "host" {
  name                = "ip-${local.name}"
  resource_group_name = azurerm_resource_group.host.name
  location            = azurerm_resource_group.host.location
  allocation_method   = "Static"
  sku                 = "Standard"
  ip_version          = "IPv4"
  tags                = local.tags
}

resource "azurerm_network_interface" "host" {
  name                = "nic-${local.name}"
  resource_group_name = azurerm_resource_group.host.name
  location            = azurerm_resource_group.host.location
  tags                = local.tags

  ip_configuration {
    name                          = "primary"
    subnet_id                     = azurerm_subnet.host.id
    private_ip_address_allocation = "Dynamic"
    public_ip_address_id          = azurerm_public_ip.host.id
  }
}

resource "azurerm_linux_virtual_machine" "host" {
  name                  = "vm-${local.name}"
  resource_group_name   = azurerm_resource_group.host.name
  location              = azurerm_resource_group.host.location
  size                  = var.size
  network_interface_ids = [azurerm_network_interface.host.id]
  tags                  = local.tags

  admin_username                  = module.host.admin_username
  disable_password_authentication = true

  admin_ssh_key {
    username   = module.host.admin_username
    public_key = var.ssh_public_key
  }

  # The newest Ubuntu LTS, as the fleet's CI runners use.
  source_image_reference {
    publisher = "Canonical"
    offer     = "ubuntu-26_04-lts"
    sku       = "server"
    version   = "latest"
  }

  os_disk {
    name                 = "disk-${local.name}"
    caching              = "ReadWrite"
    storage_account_type = "StandardSSD_LRS"
  }

  custom_data         = base64encode(module.host.user_data)
  secure_boot_enabled = true
  vtpm_enabled        = true

  # The serial log, kept by Azure at no charge: how a failed first boot is read.
  boot_diagnostics {}

  lifecycle {
    # First-boot data runs once. Azure can only take a change to it by replacing
    # the machine, which would delete the stored mail, so an edit to
    # cloud-init.yml reaches an existing host only when it is replaced on purpose
    # (`tofu plan -replace=azurerm_linux_virtual_machine.host`).
    ignore_changes = [custom_data]
  }

  depends_on = [azurerm_subnet_network_security_group_association.host]
}

# A warning, not a cap: Azure emails the subscription's owners, and stops nothing.
resource "azurerm_consumption_budget_resource_group" "host" {
  count = var.budget_usd > 0 ? 1 : 0

  name              = "budget-${local.name}"
  resource_group_id = azurerm_resource_group.host.id
  amount            = var.budget_usd
  time_grain        = "Monthly"

  time_period {
    # A budget starts on the first day of a month.
    start_date = formatdate("YYYY-MM-01'T'00:00:00Z", plantimestamp())
  }

  notification {
    threshold      = 80
    operator       = "GreaterThanOrEqualTo"
    threshold_type = "Actual"
    contact_roles  = ["Owner"]
  }

  notification {
    threshold      = 100
    operator       = "GreaterThanOrEqualTo"
    threshold_type = "Forecasted"
    contact_roles  = ["Owner"]
  }

  lifecycle {
    ignore_changes = [time_period]
  }
}
