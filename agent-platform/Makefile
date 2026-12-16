SHELL := /bin/bash
REGISTRY ?= ghcr.io/ahmed15-apt/agent-platform
TAG      ?= dev
SERVICES := web api worker
PY_SERVICES := api worker

.PHONY: help install test lint audit run-api run-worker build build-all docker-run render

help: ## Show this help
	@grep -E '^[a-zA-Z0-9_-]+:.*?## ' $(MAKEFILE_LIST) | awk 'BEGIN {FS = ":.*?## "}; {printf "%-14s %s\n", $$1, $$2}'

install: ## Install dev dependencies for every python service
	@for s in $(PY_SERVICES); do \
		echo "== $$s"; python3 -m venv services/$$s/.venv; \
		services/$$s/.venv/bin/pip install -q --upgrade pip; \
		services/$$s/.venv/bin/pip install -q -r services/$$s/requirements-dev.txt; \
	done

test: ## Run every service's tests
	@for s in $(PY_SERVICES) web; do echo "== $$s"; (cd services/$$s && python3 -m pytest tests -q) || exit 1; done

lint: ## ruff + bandit on the python services
	@for s in $(PY_SERVICES); do echo "== $$s"; (cd services/$$s && ruff check . && bandit -q -r .) || exit 1; done

audit: ## pip-audit on each python service (direct dependencies fail)
	@for s in $(PY_SERVICES); do echo "== $$s"; (cd services/$$s && pip-audit -r requirements.txt) || exit 1; done

run-api: ## Run the api on :8080 (needs Redis for the queue, or run without it)
	cd services/api && REDIS_URL=$${REDIS_URL:-} ADMIN_ENABLED=true ./.venv/bin/uvicorn app.main:app --reload --port 8080

run-worker: ## Run the worker against the same Redis
	cd services/worker && REDIS_URL=$${REDIS_URL:-redis://localhost:6379/0} ./.venv/bin/python worker.py

build: ## Build one service: make build SERVICE=api
	docker build -t $(REGISTRY)/$(SERVICE):$(TAG) services/$(SERVICE)

build-all: ## Build all three images
	@for s in $(SERVICES); do $(MAKE) build SERVICE=$$s || exit 1; done

docker-run: ## Run the api plus a Redis, wired together
	docker network create agent-net 2>/dev/null || true
	docker run -d --rm --name agent-redis --network agent-net redis:7-alpine
	docker run -d --rm --name agent-api --network agent-net -p 8080:8080 \
		-e REDIS_URL=redis://agent-redis:6379/0 -e ADMIN_ENABLED=true $(REGISTRY)/api:$(TAG)

render: ## Render the Helm charts from the GitOps repo
	helm template web ../agent-gitops/charts/web -n agent-dev -f ../agent-gitops/environments/dev/web.yaml
	helm template api ../agent-gitops/charts/api -n agent-dev -f ../agent-gitops/environments/dev/api.yaml
