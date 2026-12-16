output "cluster_kind" {
  description = "Which path was provisioned."
  value       = module.cluster.kind
}

output "cluster_endpoint" {
  description = "Kubernetes API endpoint."
  value       = module.cluster.endpoint
}

output "kubeconfig_path" {
  description = "Where the kubeconfig was written. Point KUBECONFIG at it."
  value       = module.cluster.kubeconfig_path
}

output "context_name" {
  description = "kubectl context to select."
  value       = module.cluster.context_name
}

output "next_steps" {
  description = "What to run once the cluster exists."
  value       = <<-EOT
    export KUBECONFIG=${module.cluster.kubeconfig_path}
    kubectl config use-context ${module.cluster.context_name}
    kubectl get nodes
    ../bootstrap/01-argocd.sh
  EOT
}
