# One module, two providers of a cluster, switched by var.cluster_kind.
# The interface the rest of the platform depends on is deliberately tiny:
# a kubeconfig path and an API endpoint. Everything after that is ArgoCD's job.
module "cluster" {
  source = "./modules/cluster"

  kind           = var.cluster_kind
  name           = var.cluster_name
  kubeconfig_dir = var.kubeconfig_dir

  k3d_servers    = var.k3d_servers
  k3d_agents     = var.k3d_agents
  k3d_http_port  = var.k3d_http_port
  k3d_https_port = var.k3d_https_port
  k3d_api_port   = var.k3d_api_port

  hcloud_server_type   = var.hcloud_server_type
  hcloud_location      = var.hcloud_location
  hcloud_image         = var.hcloud_image
  ssh_public_key_path  = var.ssh_public_key_path
  ssh_private_key_path = var.ssh_private_key_path
  ssh_allowed_cidrs    = var.ssh_allowed_cidrs
  k3s_version          = var.k3s_version
}
