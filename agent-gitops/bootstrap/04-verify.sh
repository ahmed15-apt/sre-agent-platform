#!/usr/bin/env bash
# Stage 8: does it actually work? This script checks, it does not fix.
set -uo pipefail
cd "$(dirname "$0")/.."

fail=0
check() {
  local label="$1"; shift
  if "$@" >/dev/null 2>&1; then
    printf '  [ok]   %s\n' "$label"
  else
    printf '  [FAIL] %s\n' "$label"
    fail=$((fail + 1))
  fi
}

echo "ArgoCD applications"
kubectl -n argocd get applications -o custom-columns='NAME:.metadata.name,SYNC:.status.sync.status,HEALTH:.status.health.status' || fail=$((fail + 1))

echo
echo "Checks"
check "agent-dev Deployment is available" kubectl -n agent-dev rollout status deploy/agent-dev --timeout=5s
check "ServiceMonitor exists" kubectl -n agent-dev get servicemonitor agent-dev
check "PrometheusRule exists" kubectl -n monitoring get prometheusrule agent-slo
check "Grafana dashboard ConfigMap exists" kubectl -n monitoring get configmap grafana-dashboard-agent-slo
check "Loki is ready" kubectl -n monitoring rollout status statefulset/loki --timeout=5s
check "Alloy DaemonSet is ready" kubectl -n monitoring rollout status daemonset/alloy --timeout=5s
check "HTTPRoute exists (Gateway API)" kubectl -n agent-dev get httproute agent-dev

echo
echo "Open the pieces"
cat <<'TXT'
  App (through Traefik):   curl -H 'Host: agent.dev.localhost' http://localhost/healthz
  Grafana:                 kubectl -n monitoring port-forward svc/kube-prometheus-stack-grafana 3000:80
                           http://localhost:3000  (admin / admin)
  Prometheus:              kubectl -n monitoring port-forward svc/kube-prometheus-stack-prometheus 9090:9090
  ArgoCD:                  kubectl -n argocd port-forward svc/argocd-server 8081:443
  Kong (if installed):     kubectl -n kong port-forward svc/kong-gateway-proxy 8000:80
                           curl -H 'Host: api.dev.localhost' http://localhost:8000/work
TXT

if [ "$fail" -gt 0 ]; then
  echo
  echo "$fail check(s) failed. Give ArgoCD a couple of minutes: the first sync"
  echo "of a stack this size is not instant. Then run this again."
  exit 1
fi
