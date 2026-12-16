#!/usr/bin/env bash
# Drive real traffic at the service so the SLIs and the burn-rate alerts have
# something to measure.
#
#   ./scripts/load.sh steady          # 2 req/s, no errors  -> green dashboard
#   ./scripts/load.sh errors          # 2 req/s, 20% errors -> fast-burn alert in ~5 min
#   ./scripts/load.sh slow            # 2 req/s, 900 ms    -> latency burn
#
# Ctrl-C stops it. Nothing here is destructive.
set -euo pipefail
cd "$(dirname "$0")/.."

mode="${1:-steady}"
namespace="${NAMESPACE:-agent-dev}"
port="${PORT:-18080}"
rate="${RATE:-2}"

kubectl -n "$namespace" port-forward "svc/$namespace" "${port}:80" >/dev/null 2>&1 &
pf_pid=$!
trap 'kill $pf_pid 2>/dev/null || true' EXIT

sleep 3
url="http://127.0.0.1:${port}/work"

case "$mode" in
  steady) query="latency_ms=80&error_rate=0" ;;
  errors) query="latency_ms=80&error_rate=0.2" ;;
  slow)   query="latency_ms=900&error_rate=0" ;;
  *)      echo "usage: $0 [steady|errors|slow]"; exit 2 ;;
esac

echo "driving ${mode} traffic at ${rate} req/s for ${namespace} (Ctrl-C to stop)"
while true; do
  for _ in $(seq 1 "$rate"); do
    curl -s -o /dev/null "${url}?${query}" || true
  done
  sleep 1
done
