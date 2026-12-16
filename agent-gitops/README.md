# agent-gitops

The platform around [agent-platform](https://github.com/ahmed15-apt/agent-platform):
three services and a Redis, deployed by ArgoCD from a library chart, with
Prometheus and Grafana, Loki, real SLOs with burn-rate alerts, and a security
chain that runs from the pull request to the running pod.

```
browser -> web (nginx) -/api-> api (FastAPI) -LPUSH-> redis -BLPOP-> worker
```

Read it in stages. Each stage works on its own, and each one ends with something
you can see. Nothing here needs the next stage to be true.

```
your laptop
  │  Stage 1: k3d (or terraform -> one Hetzner VPS running k3s)
  ▼
kubernetes
  │  Stage 2: CRDs (Gateway API)
  │  Stage 3: ArgoCD  ──────────────┐
  ▼                                 │ everything below is git
git (this repo) ────────────────────┘
  ├── charts/agent        the app as a Helm chart
  ├── environments/       dev and prod values
  ├── observability/      Prometheus values, SLO rules, Grafana dashboard
  ├── logging/            Loki and Alloy
  ├── gateway/            Kong as the API gateway
  ├── security/           namespaces, Kyverno, Falco, conftest
  ├── infra/              Terraform: the cluster itself
  └── ansible/            Ansible: the host underneath the cluster
```

## What is in here

| Path | What it is |
| --- | --- |
| `charts/agent-lib/` | A library chart: Deployment, Service, ConfigMap, ServiceAccount, HPA, PDB, ServiceMonitor, NetworkPolicy, written once |
| `charts/web/`, `charts/api/`, `charts/worker/` | Three thin charts. Each one is a `Chart.yaml`, a `values.yaml`, and eight two-line templates that call the library |
| `charts/redis/` | The queue and counter store |
| `charts/routing/` | The Ingress and the Gateway + HTTPRoutes, in their own chart because routing spans services |
| `manifests/nginx-virtualserver/` | Optional NGINX `VirtualServer` with a weighted canary. Not applied by ArgoCD, on purpose |
| `environments/dev/`, `environments/prod/` | One values file per service per environment. That is the only difference between dev and prod. |
| `argocd/` | The app-of-apps: one root Application, one file per component |
| `observability/` | kube-prometheus-stack values, 43 recording and alerting rules, four Grafana dashboards (api SLO, web edge, worker queue, cross-service overview) |
| `logging/` | Single-binary Loki and an Alloy config that parses this app's JSON logs |
| `gateway/` | Kong plugins: rate limit, API key, JWT, correlation id |
| `security/` | Namespaces with Pod Security Standards, five Kyverno policies, three Falco rules, conftest policies with unit tests |
| `infra/` | Terraform: k3d locally or a Hetzner VPS with k3s, switched by one variable |
| `ansible/` | Roles that turn a fresh Ubuntu host into a k3s host |
| `bootstrap/` | The five scripts that walk stages 0-8 by hand |
| `docs/` | `SLO.md` (the maths), `RUNBOOK.md` (what to do when an alert fires), `SECURITY.md` (the threat model) |

---

# Stage 0 - prerequisites

```bash
./bootstrap/00-prereqs.sh
```

It checks for `docker`, `k3d`, `kubectl`, `helm`, `argocd`, `jq`, `git` and
tells you what is missing. Nothing is installed for you.

**Sizing.** Everything here fits in about 4 vCPU and 6 GiB: Prometheus 512 Mi,
Grafana 384 Mi, Loki 768 Mi, Alloy ~100 Mi per node, and the app 96 Mi per
replica. Kong and Falco are the two heavy optional pieces.

---

# Stage 1 - a cluster

```bash
./bootstrap/01-cluster.sh          # k3d: 1 server, 2 agents, API on :6550
```

You get three nodes, Traefik as the ingress controller, a local-path storage
class, and metrics-server. That is the whole dependency list for the rest of
this repo.

The cloud path is the same interface:

```bash
export HCLOUD_TOKEN=...
./bootstrap/01-cluster.sh hetzner  # terraform apply, one cx22 VPS, k3s via cloud-init
```

**Why two paths.** A platform you can only run on a cloud account is a platform
you will not practise on. A platform you can only run on a laptop is a platform
you have never seen fail. `infra/` exists so the switch is a variable, not a
rewrite: `cluster_kind = "local" | "hetzner"`.

**If it goes wrong.** `k3d cluster list` to see whether the cluster exists;
`docker ps` to see whether the containers are running. On macOS, Docker Desktop
needs at least 6 GiB of memory allocated or Loki and Prometheus will OOMKill
each other.

---

# Stage 2 - the CRDs that must exist first

```bash
./bootstrap/02-crds.sh
```

Installs the Gateway API CRDs (`gateways`, `httproutes`).

**Why this is its own stage.** This is the classic GitOps ordering problem. An
Application containing an `HTTPRoute` cannot sync until the CRD exists, and the
error (`no matches for kind "HTTPRoute"`) looks like a broken manifest rather
than a missing API. Prometheus Operator and Kyverno CRDs come with their own
Helm charts, so they are handled by ArgoCD; Gateway API has no chart, so it is
installed here.

---

# Stage 3 - ArgoCD, and then never `kubectl apply` again

```bash
./bootstrap/03-argocd.sh
kubectl -n argocd get applications -w
```

ArgoCD is installed imperatively because something has to be the first thing
that trusts git. From here on, the only thing you apply by hand is
`argocd/root-app.yaml`, and even that is done by the script.

**What you should see, in order.** The `root` Application appears, then it
creates the platform Applications (namespaces, kube-prometheus-stack, loki,
alloy, dashboards, kyverno, kyverno-policies, kong, kong-plugins) and two
ApplicationSets, one per environment. Each ApplicationSet expands into six
Applications: redis, api, api-canary, worker, web, routing. The dev set syncs
itself; the prod set sits `OutOfSync` on purpose, because prod needs a human to
press Sync.

**Why app-of-apps and not one giant Application.** One Application per component
means one sync status per component, one rollback per component, and a failure
in Loki cannot block a deploy of the app. It also means ArgoCD's UI tells you
what is broken instead of telling you that something is.

**If it goes wrong.** The first sync of `agent-dev` can fail once on the
`ServiceMonitor` if it lands before the Prometheus Operator CRDs. Retry is
configured (10 attempts, exponential backoff), so it converges on its own. If it
does not, look at the Application's events: `kubectl -n argocd describe app agent-dev`.

---

# Stage 4 - the charts, and why there is a library chart

```bash
helm template api charts/api -n agent-dev -f environments/dev/api.yaml | less
helm template web charts/web -n agent-dev -f environments/dev/web.yaml | less
```

Three services would mean three copies of the same Deployment, Service, probes,
NetworkPolicy and ServiceMonitor. Instead:

- **`charts/agent-lib`** is a *library* chart (`type: library`). It cannot be
  installed on its own; it exports named templates that take a small dict:
  `{{ include "agent-lib.deployment" (dict "root" $ "values" .Values) }}`.
- **`charts/web`, `charts/api`, `charts/worker`** are thin. Each has eight
  template files of two lines, and a `values.yaml` that describes what is
  different about that service.

That is the pattern worth learning: the *shape* of a workload lives in one
place, the *differences* live in values. Adding a service is a chart directory
with a values file and six lines in the ApplicationSet.

| Decision | Why |
| --- | --- |
| `replicas` omitted when `autoscaling.enabled` | The HPA owns that field. If the Deployment also declared it, ArgoCD self-heal would reset it on every sync and fight the HPA forever. |
| Startup + liveness + readiness on different paths | Liveness (`/healthz`) does no I/O, so a dependency outage removes the pod from the Service instead of restarting it. Readiness (`/readyz`) checks Redis. |
| `preStop` sleep | Gives the Service endpoints time to drop the pod before the process stops. Without it, a rolling update drops requests even with correct probes. |
| `readOnlyRootFilesystem: true` | Works because nothing writes to disk. The web tier gets three `emptyDir`s (`/var/cache/nginx`, `/var/run`, `/tmp`) because nginx needs them; the api gets one for `/tmp`. |
| ServiceAccount with no token, no Role - except the api | web and worker never call the API server, so they get no credential at all. The api's diagnosis agent does, so it gets a token and a read-only Role, scoped to its own namespace. That one exception is the whole reason Stage 12 exists. |
| Anti-affinity `preferred`, not `required` | On a single-node k3d cluster a required rule leaves the second replica Pending forever. |
| NetworkPolicy, per service | api: ingress from the ingress controller, Kong, Prometheus and its own namespace; egress to Redis. worker: ingress from Prometheus only, because nothing calls it. web: egress to the api only. Redis: ingress from the two app namespaces only. |
| No HPA on the worker | A worker scales on queue depth, not CPU. This project does not ship a queue-depth autoscaler; KEDA is the next step, and saying so beats an HPA that never reacts. |

# Stage 5 - five ways in, and which ones are alternatives

`charts/routing` owns the edge, because it is the only object that knows about
all the services.

| Path | What it is | Default? |
| --- | --- | --- |
| Standard **Ingress** (Traefik) | `/` to web, `/api` to api. The simple path. | **Yes** |
| Gateway API **Gateway + HTTPRoute** | The same split as a portable standard. Two hosts: a public one and `api.*` that carries Kong plugins. | **Yes** |
| **Kong** | API gateway on the `api.*` host: rate limiting, API key, JWT, correlation id. | **Yes**, optional to delete |
| NGINX **VirtualServer** | `manifests/nginx-virtualserver/`: a 90/10 canary between `api` and `api-canary`, active health checks, `return 403` on metrics. | **No**, opt-in, needs NGINX IC |
| VirtualServer **Route** | Delegation: `/v2` in its own object. | **No**, same folder |

Ingress and Gateway API run together on different hosts, which is fine and
deliberate: Traefik owns `agent.dev.localhost`, Kong owns `api.dev.localhost`.
VirtualServer is the one that must not run alongside them: two ingress
controllers claiming the same host produce the bug where a request sometimes
lands on the right backend and nothing in the logs says why. That folder has its
own README with the exact steps.

**Why no VirtualServer by default, and why no third "VirtualServer" of our own.**
VirtualServer is an NGINX Ingress Controller CRD: same job as an Ingress, tied to
one vendor. It earns its place here for one reason, the weighted split, which a
plain Ingress cannot express without vendor annotations. Gateway API does that
portably, so it is the default and VirtualServer is the optional extra.

**The canary.** `api-canary` is not a different application: it is the same chart
with a different image tag, deployed as its own release (`environments/dev/api-canary.yaml`).
The VirtualServer splits 90/10 between the two Services; the Grafana overview
dashboard shows both under the same `app.kubernetes.io/name` label, which is how
you tell whether the canary is behaving.

**If it goes wrong.** Kong returns 404: check the HTTPRoute's `parentRefs` and
that the `kong` namespace is allowed by the NetworkPolicy (see
`networkPolicy.ingressFromNamespaces` in the service values). Kong returns 401 on
`/api/work`: that is the JWT plugin working, not a bug.

# Stage 6 - observability: Prometheus and Grafana

```bash
kubectl -n monitoring port-forward svc/kube-prometheus-stack-grafana 3000:80
# http://localhost:3000  admin / admin  (laptop only, obviously)
# Dashboards -> SRE -> agent-service / SLO
```

Four dashboards, each committed as JSON in `observability/dashboards/` and
shipped as a ConfigMap with the `grafana_dashboard` label. Grafana's sidecar
loads them, so they travel with the app instead of living in someone's browser:
**api / SLO**, **web / edge**, **worker / queue**, and a cross-service
**overview** to start from. `scripts/sync-dashboard.sh` regenerates the
ConfigMaps from the JSON, so the JSON is the only thing you edit.

**Four rows, in the order you should read them:**

1. **Golden signals** - traffic, errors, latency percentiles, in-flight. The
   first four numbers to look at, always.
2. **SLO** - the availability SLI against its objective, the burn rate at three
   windows, the error budget remaining, the latency SLI. This is the row that
   answers "are we allowed to ship".
3. **Capacity** - business volume, CPU throttling, HPA current vs desired,
   restarts. Throttling with a low limit looks exactly like a slow application,
   so check it before reading code.
4. **Logs** - Loki, filtered by the same namespace variable.

**Why the queries use recording rules.** Every panel that can read
`slo:agent_availability:burn_rate_1h` does. The dashboard and the alerts then
compute the same thing from the same place, so they cannot disagree, which is
the usual way a team ends up trusting neither.

**If it goes wrong.** Empty panels with a working Prometheus almost always mean
the ServiceMonitor was not selected. Check
`kubectl -n monitoring get servicemonitor` and Prometheus's
Status -> Targets page. `serviceMonitorSelectorNilUsesHelmValues: false` in the
values is what makes the app's ServiceMonitor visible to the operator's
Prometheus at all.

---

# Stage 7 - logging: Loki, not the ELK stack

```bash
kubectl -n monitoring port-forward svc/loki 3100:3100
kubectl -n monitoring logs -l app.kubernetes.io/name=alloy --tail=20
```

**What it is.** Loki stores log lines with labels instead of indexing every
word. Elasticsearch indexes everything, which is why it needs gigabytes of RAM
and a JVM to answer the same question on a laptop. Loki costs about 200 MiB and
answers "show me the errors from agent-dev in the last hour" perfectly well.
What it does not do is full-text search across years of logs, and that is a real
tradeoff, not a hidden one: if you need that, you need Elasticsearch or a paid
log service, and you also need the cluster to be bigger than a laptop.

**Alloy, not Promtail.** Promtail reached end-of-life in March 2026. Alloy is
the supported collector, and it is a general pipeline (discovery, relabel,
process, write) rather than a single-purpose shipper. `logging/alloy/values.yaml`
has the whole config inline, commented stage by stage.

**The pipeline, in order:** discover pods in `agent-dev` and `agent-prod` →
turn pod metadata into labels → build the `/var/log/pods/...` path → tail it →
parse the JSON the app writes → promote `level`, `event` and `route` to labels
and keep `request_id` as structured metadata → push to Loki.

**Why `request_id` is not a label.** Labels are indexed and define a stream. A
label with unbounded values (a uuid per request) creates one stream per request
and destroys Loki. `route` has three values; `request_id` has millions. That
distinction is the whole skill of using Loki well.

Try it in Grafana's Explore view:

```logql
{namespace="agent-dev"} | json | level="error"
{namespace="agent-dev"} | json | route="/work" | duration_ms > 500
sum by (level) (count_over_time({namespace=~"agent-.*"} | json [5m]))
```

**If it goes wrong.** No logs at all: `kubectl -n monitoring logs ds/alloy` -
usually a permission problem reading `/var/log/pods`, which is why that
DaemonSet runs as root. Logs present but no labels: the JSON stage did not match,
which means the app changed its field names.

---

# Stage 8 - SLOs, error budgets, and alerts that mean something

```bash
kubectl -n monitoring get prometheusrule agent-slo -o yaml | less
```

Two SLIs, both measured only on `/work` (probes and scrapes are excluded: a
failed readiness probe is not a user-visible error):

| SLI | Definition | Objective | Budget |
| --- | --- | --- | --- |
| Availability | share of requests that did not return 5xx | 99.5% over 30d | 3h 36m of full failure |
| Latency | share of requests answered in under 300 ms | 95% over 30d | 5% of requests may be slow |

**Why burn rate instead of a threshold.** "Error rate > 1%" fires on a single
blip and stays quiet during a slow bleed. Burn rate compares the current error
rate to the budget: 1.0 spends the budget exactly over 30 days, 14.4 spends 2%
of it in an hour. The rules use Google's multi-window pattern:

| Alert | Long window | Short window | Burn rate | Budget spent | Severity |
| --- | --- | --- | --- | --- | --- |
| `AgentAvailabilityBurnRateCritical` | 1h | 5m | > 14.4 | 2% in 1h | page |
| `AgentAvailabilityBurnRateHigh` | 6h | 30m | > 6 | 5% in 6h | page |
| `AgentAvailabilityBurnRateSlow` | 3d | 6h | > 1 | 10% in 3d | ticket |

Both windows must breach. The long window makes the alert precise; the short
window makes it reset quickly once the incident is over, instead of keeping the
pager open for the whole long window.

**See it fire, in about five minutes:**

```bash
./scripts/load.sh errors     # 2 req/s with a 20% error rate
# in another terminal
kubectl -n monitoring port-forward svc/kube-prometheus-stack-prometheus 9090:9090
# http://localhost:9090/alerts
```

20% errors against a 0.5% budget is a burn rate of 40, well past the 14.4 page
threshold. Ctrl-C the load and the alert clears after the short window.

**The worker's SLI is not a request rate.** Nothing calls a worker, so the
question is "are we keeping up": the share of time the queue is under 50 jobs
(target 99% over 30d). Alerts: `WorkerQueueBacklog` (depth over 100 for 10
minutes), `WorkerNotProcessing` (queue not empty, zero successes for 10 minutes),
and a freshness burn rate. A worker that is up, healthy and doing nothing is
exactly what those three catch.

**The two alerts that are not about the SLO:**

- `AgentDown` - every target in the namespace is unscraped. You do not need a
  budget to know that is bad.
- `AgentNoTraffic` - no business requests for 30 minutes. An SLI with no traffic
  is 100% healthy and completely meaningless, which is how a green dashboard
  lies during an outage.

The maths, worked through, is in `docs/SLO.md`. What to do when each alert
fires is in `docs/RUNBOOK.md`.

---

# Stage 9 - security, from the pull request to the running pod

Full threat model and the reasoning behind each control: `docs/SECURITY.md`.
This is the map.

| Stage | Tool | Where | What it stops |
| --- | --- | --- | --- |
| Code | Semgrep, Bandit | agent-service CI | `eval`, `shell=True`, a hardcoded credential, a missing timeout. Static: it reads code and never runs it. |
| Behaviour | OWASP ZAP baseline | agent-service CI | What the running container actually does over HTTP. Dynamic: it attacks the built image. SAST and DAST are different questions, and you want both. |
| Secrets | gitleaks, pre-commit | both repos | A key in a commit, before it is public. |
| Dependencies | pip-audit, Dependabot | agent-service CI | A CVE in a library, split into direct (fails) and transitive (reported). |
| Container | Trivy, Hadolint, Syft | agent-service CI | OS and library CVEs in the image, a bad Dockerfile, and an SBOM so tomorrow's CVE can be answered. |
| Signing | Cosign, BuildKit provenance | agent-service CI | An image that did not come out of this pipeline. |
| Manifests | conftest, Checkov, kubeconform | **this repo's CI** | A missing limit, a writable root filesystem, a `latest` tag, a root container, a schema error - on the pull request, before the cluster. |
| Admission | Kyverno (5 policies) | cluster | The same rules again, for a `kubectl apply` that skipped CI. Plus signature verification. |
| Pod Security | PSS `restricted` on the namespaces | cluster | Privileged pods, host namespaces, capabilities. Built into Kubernetes, costs nothing. |
| Runtime | Falco (3 custom rules) | cluster | A shell inside the container, a write to `/usr`, a read of `/etc/shadow`. The only layer that sees behaviour after admission. |
| Network | default-deny NetworkPolicy | cluster | East-west movement. The app talks to DNS and nothing else. |
| Host | Ansible hardening, ufw, fail2ban | `ansible/` | The layer below the cluster: open ports, password SSH, no security updates. |

**Try to break it.** These are the three exercises that make the chain real:

```bash
# 1. A root pod is refused by the API server itself (Pod Security Standards)
kubectl -n agent-dev run bad --image=nginx --overrides='{"spec":{"containers":[{"name":"bad","image":"nginx","securityContext":{"runAsUser":0}}]}}'
# 2. A pod with no limits is refused by Kyverno
kubectl -n agent-dev run bad2 --image=nginx --dry-run=server -o yaml
# 3. A manifest that fails the policy fails the pull request
conftest test --policy security/conftest/policy security/conftest/examples/bad-deployment.yaml
```

**What is deliberately not blocking.** Kyverno's signature policy is `Audit`,
because keyless verification needs to reach Fulcio and Rekor and read a public
image, and on a laptop with a private GHCR package it cannot. Everything else is
`Enforce`. Checkov skips four checks in CI (`CKV_K8S_15`, `_43`, `_31`, `_37`)
that a rendered Helm chart always trips; the reasons are in the workflow.

---

# Stage 10 - Terraform: the cluster as code

```bash
cd infra
terraform init
terraform plan      # local path: creates a k3d cluster
terraform apply
terraform output -raw next_steps
```

| File | What it holds |
| --- | --- |
| `variables.tf` | One switch (`cluster_kind`) and the variables each path needs |
| `modules/cluster/local_k3d.tf` | `terraform_data` + `k3d` CLI, kubeconfig written to `~/.kube/agent-local.yaml` |
| `modules/cluster/hetzner_k3s.tf` | SSH key, firewall, one server, cloud-init installs k3s, kubeconfig pulled back over SSH |
| `modules/cluster/cloud-init.yaml.tftpl` | The first boot: k3s and nothing else |
| `backend.tf.example` | S3 + DynamoDB locking, with the exact commands to create the table |

**Why the switch is a variable and not two folders.** The platform above the
cluster is identical either way, so the only thing that should change is how the
cluster is obtained. The module's output contract is three values - kubeconfig
path, context name, endpoint - and everything downstream depends on those.

**Why the cloud path is boring on purpose.** One VPS, k3s from cloud-init, no
managed control plane, no Hetzner load balancer integration. You can SSH into
it and read the logs. A platform you cannot debug is not a platform you own.

**State.** Local by default because the dev path creates a laptop cluster and
there is nothing to share. For the cloud path, `backend.tf.example` has the S3 +
DynamoDB configuration, and the reason for each part: versioning so a corrupted
state file is recoverable, and a lock table so two applies cannot race.

---

# Stage 11 - Ansible: the host underneath

```bash
cd ansible
ansible-galaxy collection install -r requirements.yml
cp inventory.example.ini inventory.ini
ansible-playbook -i inventory.ini site.yml --check --diff
ansible-playbook -i inventory.ini site.yml
```

Seven roles in a deliberate order: `common` → `hardening` → `firewall` →
`docker` → `k3s_prereqs` → `k3s` → `cli_tools`. The order and the reasoning are
in `ansible/README.md`.

**The boundary.** Terraform creates a machine. Ansible prepares it. ArgoCD owns
everything above the cluster. Nothing in the playbook runs `kubectl apply` or
`helm install`, and that is the rule that keeps the three tools from overlapping.

**Dry-run it against something disposable.** `--check --diff` on a real host,
or the `[k3s_local]` group in `inventory.example.ini` inside a container. The
playbook edits `sshd_config` and enables a firewall; it is not a thing to point
at your laptop out of curiosity.

---

# Stage 12 - the diagnosis agent, and the RBAC that keeps it honest

`POST /diagnose` reads the namespace, asks a model what is wrong, and returns a
structured answer: severity, root cause, evidence with the tool that produced
each fact, ordered suggested actions, and a confidence. `GET /diagnose/health`
is the same scan with no model, no key and no cost.

It ships on `mock`, which answers from fixtures in the image, so this stage works
on a fresh clone with nothing signed up for:

```bash
kubectl -n agent-dev port-forward svc/api 8080:80 &
curl -s localhost:8080/diagnose/health?namespace=agent-dev | jq
curl -s -X POST localhost:8080/diagnose \
  -H 'content-type: application/json' \
  -d '{"namespace":"agent-dev","question":"why is the worker not ready?"}' | jq
```

**Two independent safety layers, and you should check both.**

```bash
# 1. What the ServiceAccount may do. Read the list: get, list, watch. Nothing else.
kubectl -n agent-dev auth can-i --list --as=system:serviceaccount:agent-dev:api
kubectl -n agent-dev auth can-i delete pods --as=system:serviceaccount:agent-dev:api   # no
kubectl -n agent-dev auth can-i get secrets  --as=system:serviceaccount:agent-dev:api   # no

# 2. What the code can form. The allowlist is closed; a name outside it is refused
#    before any request is made, and the refusal is a metric.
grep -n 'TOOL_ALLOWLIST' ../agent-platform/services/api/app/diagnose/tools.py
```

Layer 1 is `charts/api/templates/rbac.yaml`. Layer 2 is
`app/diagnose/tools.py`. The agent is read-only because the API server says so,
not because the model was asked nicely.

**Switching to a real model.** Gemini and NVIDIA share one OpenAI-compatible
client, so this is a base URL, a model name and a key:

```bash
# The key goes in a Secret, never in Git. It is injected with envFrom.
kubectl -n agent-dev create secret generic api --from-literal=LLM_API_KEY='...'

# The provider goes in Git, because selfHeal would revert a kubectl edit.
#   environments/dev/api.yaml
#     LLM_PROVIDER: gemini          # or nvidia
#     LLM_MODEL: gemini-2.5-flash   # or a model from build.nvidia.com
git commit -am "try a real model" && git push
```

NVIDIA's catalogue is at `build.nvidia.com`; its endpoint is
`https://integrate.api.nvidia.com/v1`. Gemini's OpenAI-compatible endpoint is
`https://generativelanguage.googleapis.com/v1beta/openai`. `LLM_BASE_URL`
overrides either one, which is how you point at a local Ollama or vLLM without
touching code.

**The dashboard.** Grafana → SRE → `agent-platform / AIOps`. Four numbers worth
watching: diagnoses per hour by outcome, tool calls by tool, tokens per minute
(that is the bill), and refused tool calls, which should sit at zero.

**What it can and cannot do.** It reads pods, pod logs, events, deployments,
replicasets and services in one namespace, and it can query Prometheus. It
cannot read Secrets or ConfigMaps, cannot exec, cannot scale, cannot restart,
cannot apply anything. It also cannot see anything outside the namespace its
Role covers, which is why `DIAGNOSE_NAMESPACES` exists as a second bound.

---

# Stage 13 - teardown and what to do next

```bash
k3d cluster delete agent          # or: make clean
cd infra && terraform destroy     # cloud path
```

**Exercises that will teach you more than reading this:**

1. Break readiness (`POST /_admin/dependency?healthy=false` in dev) and watch
   the pod leave the Service without restarting. That is the difference between
   liveness and readiness, and it is worth seeing once.
2. Set `WORK_ERROR_RATE` to 0.3 in dev and watch the burn-rate alert fire, then
   read `docs/RUNBOOK.md` and follow the steps as if it were real.
3. Set `autoscaling.minReplicas` to 1, then run `./scripts/load.sh slow` and
   watch the HPA scale while the latency SLO burns. Decide what you would change
   first: the limit, the replica count, or the objective.
4. Delete `argocd/apps/40-falco.yaml` and `60-kong.yaml`, sync, and see how much
   of the laptop comes back. That is capacity planning with a number attached.
5. Flip Kyverno's signature policy to `Enforce` and watch every pod get blocked.
   Then fix it by making the package public. That is the supply chain, end to end.
6. Ask the diagnosis agent about a namespace that is healthy and read what it
   does with the absence of evidence: it should say so and lower its confidence,
   not invent a fault. That is the hardest part of an AI agent to get right.

---

# Appendix - what is verified, and what is not

Honest status, because a project that claims more than it does is worse than a
smaller one that does not.

**Verified without a cluster (in CI and locally):**

- `helm lint` and `helm template` for every chart in both environments (12 renders)
- `helm dependency build` resolves the library chart from `charts/agent-lib`
- `kubeconform` schema validation of every rendered manifest
- `conftest` + `opa test`: the policies pass on the chart and reject the broken example
- `yamllint` across every YAML file
- The Grafana dashboard JSON parses and the ConfigMap contains it
- The Prometheus rules parse (`promtool check rules`)
- `terraform fmt` and `terraform validate`
- `ansible-lint` and `ansible-playbook --syntax-check`
- `terraform init` against the real provider registry
- The diagnosis agent's unit tests: the loop, the round cap, a failing tool, a
  refused write tool name, the namespace allowlist, the log-line cap, the rate
  limit, the cache, and schema validation (`make test` in `agent-platform`)
- The rendered Role and RoleBinding parse and pass `kubeconform`: the verbs in
  them are `get`, `list`, `watch`, and the resources are the five listed

**Needs a real cluster, and has not been run end to end here:**

- ArgoCD actually syncing the two ApplicationSets, the HPA scaling, Prometheus
  scraping, Loki ingesting, Kong routing to the canary
- Kong serving the HTTPRoute, Kyverno admitting or rejecting pods, Falco loading
  its eBPF probe
- The cloud path: no Hetzner account was used, so `terraform apply` was validated
  but never applied
- The diagnosis agent reading a real API server: the HTTP client, the RBAC
  refusal path (403), the log subresource and the Prometheus query were never
  exercised against a live cluster, only against a fake in the tests and against
  fixtures in mock mode
- A real model call: `mock` needs no key, and neither Gemini nor NVIDIA was
  called with a real key here. The request shape is OpenAI-compatible and
  tested only for the payload it builds

If a stage does not come up, the "if it goes wrong" note under that stage is
where to look first, and `./bootstrap/04-verify.sh` checks the pieces
individually rather than telling you the whole thing failed.
