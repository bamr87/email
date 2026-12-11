# The interface every provider root shares (../README.md, "The interface").

output "public_address" {
  description = "The address mail servers connect to: the value of the domain's `mail` A record."
  value       = azurerm_public_ip.host.ip_address
}

output "admin_username" {
  description = "The login name on the machine."
  value       = module.host.admin_username
}

output "name" {
  description = "The machine's name."
  value       = azurerm_linux_virtual_machine.host.name
}
