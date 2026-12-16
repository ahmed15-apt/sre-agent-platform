#!/usr/bin/env bash
# Stage 0: check the laptop has what the rest of the stages need.
# Nothing is installed here on purpose: you should see what is missing and
# decide how to install it, not have a script do it silently.
set -uo pipefail

ok=0
missing=0

check() {
  local name="$1" hint="$2"
  if command -v "$name" >/dev/null 2>&1; then
    printf '  [ok]      %-10s %s\n' "$name" "$("$name" version 2>/dev/null | head -1 || echo present)"
    ok=$((ok + 1))
  else
    printf '  [missing] %-10s %s\n' "$name" "$hint"
    missing=$((missing + 1))
  fi
}

echo "Checking prerequisites"
check docker  "https://docs.docker.com/engine/install/"
check k3d     "https://k3d.io/#installation"
check kubectl "https://kubernetes.io/docs/tasks/tools/"
check helm    "https://helm.sh/docs/intro/install/"
check argocd  "https://argo-cd.readthedocs.io/en/stable/cli_installation/"
check jq      "your package manager"
check git     "your package manager"

echo
if [ "$missing" -gt 0 ]; then
  echo "$missing missing. Install them, then run this again."
  exit 1
fi
echo "All present ($ok). Next: bootstrap/01-cluster.sh, or ../infra with terraform."
