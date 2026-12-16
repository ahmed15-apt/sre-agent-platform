# The cloud path: one VPS, k3s installed by cloud-init, kubeconfig pulled back
# over SSH. Deliberately boring: no load balancer, no managed control plane, no
# Hetzner-specific integration to learn. The point is to show the same platform
# on a real server, not to hide the server.
resource "hcloud_ssh_key" "this" {
  count = local.is_hetzner ? 1 : 0

  name       = "${var.name}-${var.kind}"
  public_key = file(pathexpand(var.ssh_public_key_path))
}

resource "hcloud_firewall" "this" {
  count = local.is_hetzner ? 1 : 0

  name = "${var.name}-k3s"

  rule {
    direction  = "in"
    protocol   = "tcp"
    port       = "22"
    source_ips = var.ssh_allowed_cidrs
  }

  # The Kubernetes API. Restrict this: an open 6443 is an open control plane.
  rule {
    direction  = "in"
    protocol   = "tcp"
    port       = "6443"
    source_ips = var.ssh_allowed_cidrs
  }

  rule {
    direction  = "in"
    protocol   = "tcp"
    port       = "80"
    source_ips = ["0.0.0.0/0", "::/0"]
  }

  rule {
    direction  = "in"
    protocol   = "tcp"
    port       = "443"
    source_ips = ["0.0.0.0/0", "::/0"]
  }
}

resource "hcloud_server" "this" {
  count = local.is_hetzner ? 1 : 0

  name         = "${var.name}-${var.kind}"
  server_type  = var.hcloud_server_type
  image        = var.hcloud_image
  location     = var.hcloud_location
  ssh_keys     = [hcloud_ssh_key.this[0].id]
  firewall_ids = [hcloud_firewall.this[0].id]

  labels = {
    managed_by = "terraform"
    purpose    = "k3s-platform"
  }

  user_data = templatefile("${path.module}/cloud-init.yaml.tftpl", {
    k3s_version = var.k3s_version
    cluster     = var.name
  })
}

resource "terraform_data" "kubeconfig" {
  count = local.is_hetzner ? 1 : 0

  depends_on       = [hcloud_server.this]
  triggers_replace = hcloud_server.this[0].id

  provisioner "local-exec" {
    interpreter = ["/bin/bash", "-c"]
    command     = <<-EOT
      set -euo pipefail
      ip="${hcloud_server.this[0].ipv4_address}"
      key="${pathexpand(var.ssh_private_key_path)}"
      ssh_opts="-i $key -o StrictHostKeyChecking=accept-new -o UserKnownHostsFile=/dev/null -o ConnectTimeout=10 -o LogLevel=ERROR"

      for attempt in $(seq 1 40); do
        if ssh $ssh_opts "root@$ip" 'test -s /etc/rancher/k3s/k3s.yaml' 2>/dev/null; then
          break
        fi
        echo "waiting for k3s on $ip (attempt $attempt/40)"
        sleep 15
      done

      mkdir -p "$(dirname "${local.kubeconfig_path}")"
      ssh $ssh_opts "root@$ip" 'cat /etc/rancher/k3s/k3s.yaml' \
        | sed "s|https://127.0.0.1:6443|https://$ip:6443|g" \
        | sed "s|name: default|name: ${local.context_name}|g" \
        > "${local.kubeconfig_path}"
      chmod 600 "${local.kubeconfig_path}"
      echo "kubeconfig written to ${local.kubeconfig_path}"
    EOT
  }
}
