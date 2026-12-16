terraform {
  required_version = ">= 1.6.0"

  required_providers {
    hcloud = {
      source  = "hetznercloud/hcloud"
      version = "~> 1.49"
    }
  }

  # Local state by default: the dev path creates a k3d cluster on your laptop,
  # and there is nothing to share. For the cloud path, copy
  # backend.tf.example to backend.tf and run:
  #
  #   terraform init -migrate-state
  #
  # That moves state into S3 with DynamoDB locking, so two people cannot apply
  # at the same time.
}

provider "hcloud" {
  # Empty when the cluster is local: no Hetzner resources are created, and the
  # provider tolerates a missing token as long as nothing calls it.
  token = var.hcloud_token
}
