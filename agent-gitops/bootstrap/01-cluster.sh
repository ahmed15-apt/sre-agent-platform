#!/usr/bin/env bash
# Stage 1: a cluster.
#
# Two paths, one result: a kubeconfig and a working API server.
#   ./bootstrap/01-cluster.sh            -> k3d on this machine
#   ./bootstrap/01-cluster.sh hetzner    -> one Hetzner VPS running k3s (terraform)
set -euo pipefail
cd "$(dirname "$0")/.."

path="${1:-local}"

case "$path" in
  local)
    command -v k3d >/dev/null || { echo "k3d is not installed"; exit 1; }
    if k3d cluster list | awk '{print $1}' | grep -qx agent; then
      echo "k3d cluster 'agent' already exists"
    else
      k3d cluster create agent \
        --servers 1 --agents 2 \
        --api-port 6550 \
        -p "80:80@loadbalancer" -p "443:443@loadbalancer" \
        --wait
    fi
    mkdir -p "$HOME/.kube"
    k3d kubeconfig get agent > "$HOME/.kube/agent-local.yaml"
    chmod 600 "$HOME/.kube/agent-local.yaml"
    echo
    echo "export KUBECONFIG=$HOME/.kube/agent-local.yaml"
    echo "kubectl config use-context k3d-agent"
    ;;
  hetzner)
    cd infra
    terraform init
    terraform apply -auto-approve
    echo
    terraform output -raw next_steps
    ;;
  *)
    echo "usage: $0 [local|hetzner]"
    exit 2
    ;;
esac
