#!/usr/bin/env bash
# Stage 3: ArgoCD itself, then the app-of-apps.
#
# ArgoCD is the one component installed imperatively, and that is deliberate:
# something has to be the first thing that trusts git. After this script,
# nothing is applied by hand again.
set -euo pipefail
cd "$(dirname "$0")/.."

ARGOCD_VERSION="${ARGOCD_VERSION:-v2.13.3}"
REPO_URL="${REPO_URL:-https://github.com/ahmed15-apt/agent-gitops.git}"

echo "== installing ArgoCD ${ARGOCD_VERSION}"
kubectl create namespace argocd --dry-run=client -o yaml | kubectl apply -f -
kubectl apply -n argocd -f "https://raw.githubusercontent.com/argoproj/argo-cd/${ARGOCD_VERSION}/manifests/install.yaml"

echo "== waiting for the server"
kubectl -n argocd rollout status deploy/argocd-server --timeout=300s
kubectl -n argocd rollout status deploy/argocd-repo-server --timeout=300s

echo "== initial admin password"
kubectl -n argocd get secret argocd-initial-admin-secret -o jsonpath='{.data.password}' | base64 -d
echo

echo "== applying the root application (repo: ${REPO_URL})"
sed "s|https://github.com/ahmed15-apt/agent-gitops.git|${REPO_URL}|g" argocd/root-app.yaml | kubectl apply -f -

cat <<'TXT'

ArgoCD UI:
  kubectl -n argocd port-forward svc/argocd-server 8081:443
  open https://localhost:8081   (user: admin, password printed above)

Watch the apps appear:
  kubectl -n argocd get applications -w

TXT
