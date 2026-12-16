variable "kind" {
  description = "'local' or 'hetzner'."
  type        = string
}

variable "name" {
  description = "Cluster name."
  type        = string
}

variable "kubeconfig_dir" {
  description = "Directory to write the kubeconfig into."
  type        = string
}

variable "k3d_servers" {
  type    = number
  default = 1
}

variable "k3d_agents" {
  type    = number
  default = 2
}

variable "k3d_http_port" {
  type    = number
  default = 80
}

variable "k3d_https_port" {
  type    = number
  default = 443
}

variable "k3d_api_port" {
  type    = number
  default = 6550
}

variable "hcloud_server_type" {
  type    = string
  default = "cx22"
}

variable "hcloud_location" {
  type    = string
  default = "fsn1"
}

variable "hcloud_image" {
  type    = string
  default = "ubuntu-24.04"
}

variable "ssh_public_key_path" {
  type    = string
  default = "~/.ssh/id_ed25519.pub"
}

variable "ssh_private_key_path" {
  type    = string
  default = "~/.ssh/id_ed25519"
}

variable "ssh_allowed_cidrs" {
  type    = list(string)
  default = ["0.0.0.0/0"]
}

variable "k3s_version" {
  type    = string
  default = "v1.31.4+k3s1"
}
