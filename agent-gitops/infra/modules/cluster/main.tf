locals {
  is_local   = var.kind == "local"
  is_hetzner = var.kind == "hetzner"

  kubeconfig_path = "${pathexpand(var.kubeconfig_dir)}/${var.name}-${var.kind}.yaml"

  # k3d names its context k3d-<cluster>. The cloud path is renamed to
  # <cluster>-hetzner by the kubeconfig fetch below, so both paths produce a
  # predictable context name you can put in a shell alias.
  context_name = local.is_local ? "k3d-${var.name}" : "${var.name}-hetzner"

  endpoint = local.is_local ? "https://127.0.0.1:${var.k3d_api_port}" : "https://${try(hcloud_server.this[0].ipv4_address, "pending")}:6443"
}
