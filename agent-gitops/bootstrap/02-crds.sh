#!/usr/bin/env bash
# Stage 2: cluster-wide APIs that other things need to exist first.
#
# Ordering is the classic GitOps trap: an Application that contains a
# ServiceMonitor or an HTTPRoute cannot sync until its CRDs exist. ArgoCD will
# retry, but the first sync looking broken is a bad first impression, so these
# go in before the root application.
set -euo pipefail
cd "$(dirname "$0")/.."

GATEWAY_API_VERSION="${GATEWAY_API_VERSION:-v1.2.0}"

echo "== Gateway API CRDs ${GATEWAY_API_VERSION}"
kubectl apply -f "https://github.com/kubernetes-sigs/gateway-api/releases/download/${GATEWAY_API_VERSION}/standard-install.yaml"

echo "== waiting for the API to serve gateway.networking.k8s.io"
kubectl wait --for condition=established --timeout=60s \
  crd/gateways.gateway.networking.k8s.io \
  crd/httproutes.gateway.networking.k8s.io

echo
echo "CRDs ready. Prometheus Operator and Kyverno CRDs are installed by their"
echo "own Helm charts through ArgoCD, so they do not belong here."
