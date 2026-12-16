output "kind" {
  description = "Which path was provisioned."
  value       = var.kind
}

output "kubeconfig_path" {
  description = "Kubeconfig written by this module."
  value       = local.kubeconfig_path
}

output "context_name" {
  description = "kubectl context for the cluster."
  value       = local.context_name
}

output "endpoint" {
  description = "Kubernetes API endpoint."
  value       = local.endpoint
}

output "server_ip" {
  description = "Public IPv4 of the VPS, or null on the local path."
  value       = local.is_hetzner ? try(hcloud_server.this[0].ipv4_address, null) : null
}
