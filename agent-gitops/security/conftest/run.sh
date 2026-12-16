#!/usr/bin/env bash
# Local equivalent of the CI policy job: render the chart, then check the
# manifests. Fails if the chart stops satisfying its own policies.
set -euo pipefail
cd "$(dirname "$0")/../.."

policy=security/conftest/policy
rendered=$(mktemp)
trap 'rm -f "$rendered"' EXIT

for env in dev prod; do
  helm template "agent-$env" charts/agent -n "agent-$env" \
    -f "environments/$env/values.yaml" >> "$rendered"
done

echo "== rego unit tests"
opa test "$policy"

echo "== conftest on rendered manifests ($(grep -c '^kind:' "$rendered") objects)"
conftest test --policy "$policy" --all-namespaces "$rendered"

echo "== the bad example must fail"
if conftest test --policy "$policy" security/conftest/examples/bad-deployment.yaml > /dev/null 2>&1; then
  echo "FAIL: the deliberately broken manifest passed the policy"
  exit 1
fi
echo "OK: the broken manifest was rejected"
