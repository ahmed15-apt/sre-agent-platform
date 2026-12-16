#!/usr/bin/env bash
# Regenerate every Grafana dashboard ConfigMap from its JSON source of truth.
# Run this after editing any file in observability/dashboards/.
set -euo pipefail
cd "$(dirname "$0")/.."
exec python3 scripts/sync_dashboard.py
