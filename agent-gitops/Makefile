# Everything you need, one command each. The README walks the stages; this file
# is the shortcut once you know them.
SHELL := /bin/bash
REPO_URL ?= https://github.com/ahmed15-apt/agent-gitops.git
ENV ?= dev

.PHONY: help stage0 stage1 stage2 stage3 verify load load-errors lint template policy dashboard clean

help: ## Show this help
	@grep -E '^[a-zA-Z0-9_-]+:.*?## ' $(MAKEFILE_LIST) | awk 'BEGIN {FS = ":.*?## "}; {printf "%-14s %s\n", $$1, $$2}'

stage0: ## Check the laptop has the tools
	./bootstrap/00-prereqs.sh

stage1: ## Create the cluster (k3d). Use `make stage1-cloud` for Hetzner.
	./bootstrap/01-cluster.sh local

stage1-cloud: ## Create the cluster on Hetzner through Terraform
	./bootstrap/01-cluster.sh hetzner

stage2: ## Install the CRDs that must exist before ArgoCD syncs anything
	./bootstrap/02-crds.sh

stage3: ## Install ArgoCD and hand over to the app-of-apps
	./bootstrap/03-argocd.sh

verify: ## Check the whole stack is actually up
	./bootstrap/04-verify.sh

load: ## Steady traffic so the dashboards have data
	./scripts/load.sh steady

load-errors: ## 20% errors: triggers the fast burn-rate alert in about 5 minutes
	./scripts/load.sh errors

lint: ## helm lint + yamllint on every manifest in the repo
	helm lint charts/agent
	helm lint charts/agent -f environments/dev/values.yaml
	helm lint charts/agent -f environments/prod/values.yaml
	yamllint -c .yamllint.yaml charts argocd environments observability logging security gateway

template: ## Render the chart for one environment (ENV=dev|prod)
	helm template agent-$(ENV) charts/agent -n agent-$(ENV) -f environments/$(ENV)/values.yaml

policy: ## Rego unit tests + conftest against the rendered manifests
	./security/conftest/run.sh

dashboard: ## Regenerate the Grafana dashboard ConfigMap from the JSON
	./scripts/sync-dashboard.sh

clean: ## Delete the local cluster (asks first)
	@read -r -p "Delete the k3d cluster 'agent'? [y/N] " ans; \
	if [ "$$ans" = "y" ]; then k3d cluster delete agent; else echo "kept"; fi
