# The laptop path. No cloud account, no cost, and the same Kubernetes API the
# cloud path gives you: everything after this point (ArgoCD, Helm, the SLOs)
# cannot tell the difference.
resource "terraform_data" "k3d_cluster" {
  count = local.is_local ? 1 : 0

  triggers_replace = {
    name       = var.name
    servers    = var.k3d_servers
    agents     = var.k3d_agents
    http_port  = var.k3d_http_port
    https_port = var.k3d_https_port
    api_port   = var.k3d_api_port
  }

  provisioner "local-exec" {
    interpreter = ["/bin/bash", "-c"]
    command     = <<-EOT
      set -euo pipefail
      command -v k3d >/dev/null 2>&1 || { echo "k3d is not installed: https://k3d.io/#installation"; exit 1; }

      if k3d cluster list -o json | grep -q "\"name\": \"${var.name}\""; then
        echo "cluster ${var.name} already exists, leaving it alone"
      else
        k3d cluster create "${var.name}" \
          --servers "${var.k3d_servers}" \
          --agents "${var.k3d_agents}" \
          --api-port "${var.k3d_api_port}" \
          -p "${var.k3d_http_port}:80@loadbalancer" \
          -p "${var.k3d_https_port}:443@loadbalancer" \
          --wait
      fi

      mkdir -p "$(dirname "${local.kubeconfig_path}")"
      k3d kubeconfig get "${var.name}" > "${local.kubeconfig_path}"
      chmod 600 "${local.kubeconfig_path}"
      echo "kubeconfig written to ${local.kubeconfig_path}"
    EOT
  }

  provisioner "local-exec" {
    when        = destroy
    interpreter = ["/bin/bash", "-c"]
    command     = "k3d cluster delete ${self.triggers_replace.name} || true"
  }
}
