#!/usr/bin/env python3
"""Turn every dashboard JSON into the ConfigMap the Grafana sidecar loads."""

import json
import pathlib

out = pathlib.Path("observability/dashboards")
for js in sorted(out.glob("*.json")):
    json.loads(js.read_text())  # fail loudly on invalid JSON
    name = js.stem.replace("_", "-")
    body = "\n".join("    " + line for line in js.read_text().rstrip("\n").splitlines())
    cm = f"""# GENERATED from {js.name} by scripts/sync-dashboard.sh.
# Edit the JSON, run the script, commit both. The Grafana sidecar picks up any
# ConfigMap with the grafana_dashboard label, from any namespace.
apiVersion: v1
kind: ConfigMap
metadata:
  name: grafana-dashboard-{name}
  namespace: monitoring
  labels:
    grafana_dashboard: "1"
    app.kubernetes.io/part-of: agent-platform
  annotations:
    grafana_folder: SRE
data:
  {name}.json: |-
{body}
"""
    (out / f"configmap-{name}.yaml").write_text(cm)
    print(f"wrote configmap-{name}.yaml")
