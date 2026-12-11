output "name" {
  description = "The stem of every resource name, for example email-prod."
  value       = local.name
}

output "labels" {
  description = "The labels (tags) every resource carries."
  value       = local.labels
}

output "user_data" {
  description = "The cloud-init document the machine runs on first boot."
  value       = file("${path.module}/cloud-init.yml")
}

output "admin_username" {
  description = "The login name on the machine. There is no password login."
  value       = "fleet"
}
