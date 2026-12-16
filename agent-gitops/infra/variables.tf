variable "cluster_kind" {
  description = "Where the cluster runs: 'local' (k3d on this machine) or 'hetzner' (one Cloud VPS running k3s)."
  type        = string
  default     = "local"

  validation {
    condition     = contains(["local", "hetzner"], var.cluster_kind)
    error_message = "cluster_kind must be 'local' or 'hetzner'."
  }
}

variable "cluster_name" {
  description = "Cluster name, also used as the kubeconfig context and file name."
  type        = string
  default     = "agent"
}

# --- local (k3d) -----------------------------------------------------------

variable "k3d_servers" {
  description = "k3d server nodes. One is enough for a laptop."
  type        = number
  default     = 1
}

variable "k3d_agents" {
  description = "k3d worker nodes. Two gives the anti-affinity rule somewhere to go."
  type        = number
  default     = 2
}

variable "k3d_http_port" {
  description = "Host port mapped to the k3d load balancer's port 80."
  type        = number
  default     = 80
}

variable "k3d_api_port" {
  description = "Host port pinned to the k3d API server. Pinning it makes the endpoint predictable."
  type        = number
  default     = 6550
}

variable "k3d_https_port" {
  description = "Host port mapped to the k3d load balancer's port 443."
  type        = number
  default     = 443
}

# --- hetzner ---------------------------------------------------------------

variable "hcloud_token" {
  description = "Hetzner Cloud API token. Prefer HCLOUD_TOKEN in the environment over a tfvars file."
  type        = string
  default     = ""
  sensitive   = true
}

variable "hcloud_server_type" {
  description = "Server type. cx22 is 2 vCPU / 4 GB, enough for k3s plus this stack."
  type        = string
  default     = "cx22"
}

variable "hcloud_location" {
  description = "Hetzner location, e.g. fsn1 (Falkenstein), nbg1, hel1."
  type        = string
  default     = "fsn1"
}

variable "hcloud_image" {
  description = "Base image. The cloud-init script installs k3s on top."
  type        = string
  default     = "ubuntu-24.04"
}

variable "ssh_public_key_path" {
  description = "Path to the SSH public key that will be able to log into the server."
  type        = string
  default     = "~/.ssh/id_ed25519.pub"
}

variable "ssh_private_key_path" {
  description = "Path to the matching private key, used to fetch the kubeconfig."
  type        = string
  default     = "~/.ssh/id_ed25519"
}

variable "ssh_allowed_cidrs" {
  description = "CIDRs allowed to reach SSH (22) and the k3s API (6443). Never leave 6443 open to the world."
  type        = list(string)
  default     = ["0.0.0.0/0"]
}

variable "k3s_version" {
  description = "k3s version to install on the cloud path. Empty means latest stable."
  type        = string
  default     = "v1.31.4+k3s1"
}

variable "kubeconfig_dir" {
  description = "Where to write the kubeconfig for the created cluster."
  type        = string
  default     = "~/.kube"
}
