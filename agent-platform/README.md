# agent-platform

Three services and a datastore, small enough to read in an afternoon:

```
browser ──► web (nginx)  ──/api──►  api (FastAPI)  ──LPUSH──►  Redis  ──BLPOP──►  worker
                 │                       │                                        │
                 └─ nginx metrics :9113  └─ /metrics :8080                        └─ /metrics :9100
```

| Service | What it is | Why it exists here |
| --- | --- | --- |
| `web` | nginx serving a live status page, proxying `/api/` to the api | A real frontend tier, a real cross-service call, and a workload whose metrics come from a sidecar exporter. The page is the demo: it reads the platform's own telemetry |
| `api` | FastAPI: `/healthz`, `/readyz`, `/metrics`, `/work`, `/diagnose` | The request-driven workload: golden signals, an availability SLI, a latency SLI. Also the AIOps diagnosis agent |
| `worker` | Python loop consuming a Redis list, exporting its own metrics and writing a heartbeat key | The non-request-driven workload: no request rate, so its SLI is queue depth |
| `redis` | Queue and counter store | The dependency that makes readiness probes mean something |

`/work` on the api does three things: simulates latency and errors, enqueues a
job id with `LPUSH`, and returns. The worker `BLPOP`s it. So one browser click
crosses two services and a queue, and shows up in three sets of metrics.

## Layout

```
services/web/      nginx.conf.template, html/ (index.html, styles.css, app.js), Dockerfile, tests
services/api/      app/ (config, logging, metrics, main), app/diagnose/ (the agent), tests, Dockerfile, .semgrep, .zap
services/worker/   worker.py, tests, Dockerfile
scripts/           sca_report.py (direct vs transitive), zap_gate.py (high-risk only)
.github/workflows/ one chain per service, driven by a matrix
```

## Run it

```bash
make install && make test        # every service, no cluster, no network
make docker-run                  # api + Redis on localhost:8080
curl -s localhost:8080/work | jq
```

The api runs without Redis too (`REDIS_URL` unset): readiness then skips the
Redis check and `/work` returns `"queued": false`. That is deliberate, so the
unit tests need no datastore.

The status page needs `PROMETHEUS_URL` for its traffic and SLO numbers. Without
one it renders, with those three panels reading `unknown` - which is the same
state you get in the cluster when Prometheus is down, and the reason that state
is worth looking at once on purpose.

## Endpoints

| Service | Path | Purpose |
| --- | --- | --- |
| api | `/healthz` | liveness, no I/O |
| api | `/readyz` | readiness: checks the simulated dependency and Redis (PING) |
| api | `/metrics` | Prometheus, not instrumented itself |
| api | `/work` | `latency_ms`, `error_rate`, `units`, `fail` |
| api | `POST /diagnose` | read-only AIOps diagnosis: cluster state + model + structured answer |
| api | `GET /diagnose/health` | the rule-based scan only: no model, no key, no cost |
| api | `GET /status` | one cached payload for the status page: health, traffic, SLO, diagnoses |
| worker | `:8081/healthz`, `/readyz` | ready means "Redis works and I processed something recently" |
| worker | `:9100/metrics` | jobs, durations, queue depth |
| web | `/healthz` | static 200 |
| web | `/readyz` | proxies the api's readiness |
| web | `:9113/metrics` | nginx stub_status via `nginx-prometheus-exporter` |

## Metrics per service

| Service | Metric | Type | Used for |
| --- | --- | --- | --- |
| api | `http_requests_total{route,method,status}` | counter | availability SLI |
| api | `http_request_duration_seconds{route,method}` | histogram | latency SLI (300 ms objective) |
| api | `http_requests_in_flight`, `agent_work_in_progress` | gauge | saturation |
| api | `agent_work_requests_total{outcome}`, `agent_work_units_total{outcome}` | counter | business volume |
| worker | `worker_queue_depth` | gauge | **the worker SLI**: how far behind we are |
| worker | `worker_jobs_processed_total{outcome}` | counter | throughput and failure rate |
| worker | `worker_job_duration_seconds{outcome}` | histogram | processing time |
| worker | `worker_last_success_timestamp_seconds` | gauge | "up but stuck" detection |
| web | `nginx_http_requests_total` | counter | edge traffic |
| web | `nginx_connections_active` | gauge | edge saturation |
| api | `diagnose_requests_total{outcome}` | counter | how the agent is used, and how it fails |
| api | `diagnose_duration_seconds{outcome}` | histogram | end-to-end diagnosis time |
| api | `llm_tokens_total{provider,kind}` | counter | the model bill |
| api | `tool_calls_total{tool,outcome}` | counter | what the model read, and what it was refused |
| worker | `worker_queue_depth`, `worker_last_success_timestamp_seconds` | gauge | the worker SLI, and the heartbeat's sibling |

## The AIOps agent: `/diagnose`

The api can look at its own namespace and tell you what is wrong. It is the part
of this project that is not a copy of a tutorial: everyone builds Helm charts,
almost nobody builds an agent that diagnoses.

```
POST /diagnose {"namespace": "agent-dev", "question": "why is the worker not ready?"}
   |
   +-- rule-based snapshot: pods, events                    (no model)
   +-- loop, max 4 rounds:  model -> tool -> result -> model
   |      tools: list_pods, get_pod, get_events, get_logs,
   |             get_deployment, query_prometheus
   +-- validated Diagnosis: severity, summary, root_cause,
          evidence[] with the tool that produced each fact,
          suggested_actions[], confidence 0-1,
          affected_services[] for the status page
```

**It cannot change the cluster.** Two independent layers, and either one alone
would be enough:

1. **RBAC.** A dedicated ServiceAccount with `get/list/watch` on pods, events,
   services, deployments and replicasets, and `get` on `pods/log`. No write verb
   on anything, no Secrets, no `pods/exec`, no cluster-scoped binding. See
   `agent-gitops/charts/api/templates/rbac.yaml`.
2. **A closed tool allowlist in code.** `app/diagnose/tools.py` dispatches
   through a dict of six names. Anything else is refused before a request
   exists, and a name containing a write verb gets its own message and its own
   metric, so "the model tried to delete a pod" is visible rather than silent.

**It runs with nothing.** `LLM_PROVIDER=mock` is the default: the agent answers
from fixture cluster state in `app/diagnose/fixtures.py`, so `/diagnose` works on
a fresh clone with no key, no signup and no cluster. The mock is not a stub that
returns a canned string; it asks for two tools in sequence and builds its answer
from what they returned, so the whole loop is exercised.

**Switching to a real model.** Gemini and NVIDIA share one OpenAI-compatible
client, so only three values change:

```bash
export LLM_PROVIDER=gemini     # or nvidia
export LLM_MODEL=gemini-2.5-flash
export LLM_API_KEY=...         # in the cluster this comes from the api Secret
```

`LLM_BASE_URL` overrides the endpoint, which is how you point at a local Ollama
or vLLM. `app/diagnose/providers.py` holds the two base URLs and no vendor SDK:
one code path, three providers.

**What it can and cannot do.**

| Can | Cannot |
| --- | --- |
| Read pods, pod logs, events, deployments, replicasets, services in one namespace | Read Secrets or ConfigMaps |
| Run one PromQL instant query against the in-cluster Prometheus | Exec into a container, scale, restart, apply, delete |
| Say "the evidence does not support a conclusion" and lower its confidence | Change anything, in any namespace, by any route |
| Answer with no API key, in mock mode | Read outside the namespace its Role covers |

Operational limits, all configurable through `app/config.py`:

| Setting | Default | Why it exists |
| --- | --- | --- |
| `DIAGNOSE_MAX_ROUNDS` | 4 | A model that keeps asking for tools must not run forever. After the cap it is asked to conclude with what it has. |
| `DIAGNOSE_TIMEOUT_S` | 45 | The wall clock, checked between rounds. The endpoint returns 504 rather than hanging. |
| `DIAGNOSE_MAX_LOG_LINES` | 200 | A hard cap on `get_logs`, enforced server-side as well as in the tool. |
| `DIAGNOSE_CACHE_TTL_S` | 60 | Same namespace and same question within a minute is served from memory. |
| `DIAGNOSE_RATE_LIMIT_PER_MINUTE` | 6 | Protects the model quota. Per process, so N replicas means N times this. |
| `DIAGNOSE_NAMESPACES` | the release namespace | A second bound, in code, on top of RBAC. |

## The status page

The web tier is a live status page, not a brochure. Every value on it is measured:

| On the page | Where it comes from | If the source is down |
| --- | --- | --- |
| Per-service state (web, api, redis, worker) | `up{job="web"}` from Prometheus, a real `PING` to Redis, a heartbeat key the worker rewrites every loop, and the api answering the request | that node reads `unknown` |
| Request rate, error rate, p95 latency | PromQL over `http_requests_total` and `http_request_duration_seconds`, 5-minute window | `unknown`, never `0` |
| Availability, error budget remaining | PromQL over the same counters, 6-hour window, against the 99.5% target from `docs/SLO.md` | `unknown` |
| Recent diagnoses | the api's own ring buffer of the last few `/diagnose` answers | the list says it is unavailable |

`GET /status` assembles all of it in one call and caches the result for two
seconds, so a page on a five-second refresh costs about one Prometheus query per
two seconds rather than one per browser. The cache is per process, which is
honest: two replicas means two caches and two refresh cycles.

**The status rule, in one place** (`app/status.py::_overall`):

- `down` - the tier serving the page is down: the api is not answering, or
  Prometheus says the web target is down
- `degraded` - any service is down or degraded, or there is no metrics source to
  claim health from, or the error rate is over 1%, or p95 is over 300 ms, or the
  error budget is under 25%
- `operational` - everything up, nothing diagnosed, inside its objective

A diagnosis feeds the same rule, so the page cannot contradict itself: a real
`critical` diagnosis takes the services it names (`affected_services` in the
structured output) down in the topology, and the pill follows. A `warning` marks
them degraded. A diagnosis from the mock provider is fixture output: it carries
`sample: true`, the row is tagged `sample`, the panel says in words that those
rows do not affect the status, and the rule ignores them. Without that split,
mock mode would paint a fake incident on a healthy platform, which is worse than
showing nothing.

**When the api is unreachable** the page still renders: the pill goes to `down`,
every value becomes `unknown`, and a line above the hero says so. That is not a
special case bolted on at the end; it is the state the page was built around, and
it is tested by killing the api while the page is live.

**The background.** Behind the hero there is a slow green aurora: three soft
radial gradients (no `filter: blur()`, the gradient is the blur) animated with
`transform` only on 72-96 second cycles, plus a drifting dot grid at 9% opacity.
Both layers live inside the hero with `overflow: hidden`, sit at `z-index: 0`
under the content, and are pure CSS, so the page looks the same whether the api
answers or not. Under `prefers-reduced-motion: reduce` both stay and stop moving.
The alphas are capped so the text over them keeps its contrast; measured on the
rendered pixels against the brightest point of the aurora, `#e8edf3` is 11.8:1,
the muted grey 5.5:1, the green 8.1:1 and the red 5.0:1, and the panels below the
hero sit on the plain panel colour at 7.5-16:1.

**Accessibility and weight.** Semantic landmarks, `role="status"` live regions
for the pill and the banner, every state written as a word next to its colour
(never colour alone), AA contrast on the near-black ground, `:focus-visible`
rings, and `prefers-reduced-motion: reduce` turning off the pulse and every
transition. Three files, 31 KB total, no web font, no icon library, no analytics,
no build step: `index.html`, `styles.css`, `app.js`.

## The security chain

Every row is a working config file in this repo. Each stage catches a different
class of problem, and each one fails the build.

| Stage | Tool | Where | What it actually stops |
| --- | --- | --- | --- |
| Secrets in source | gitleaks | `.gitleaks.toml`, pre-commit, CI | An API key or token committed to the repo, before it is public. |
| SAST | Semgrep + Bandit | `services/api/.semgrep`, CI `sast` job | Bad code: `eval`, `shell=True`, a hardcoded credential, a missing timeout. Static: it reads the code and never runs it. |
| DAST | OWASP ZAP baseline | `services/api/.zap/rules.tsv`, CI `dast` job | Bad behaviour: it runs the built container with a real Redis and attacks it over HTTP. It cannot see your code, only what the service does. |
| SCA | pip-audit | `scripts/sca_report.py`, CI `sca` matrix | A dependency with a known CVE, split into direct (ours to fix, fails) and transitive (reported). |
| Dependency updates | Dependabot | `.github/dependabot.yml` | Slow drift: weekly PRs for pip, Docker and Actions. |
| Dockerfile | Hadolint | `build` job, pre-commit | A `latest` base, a missing `--no-cache-dir`, running as root. |
| Container image | Trivy | `build` job per service | OS and library CVEs in the image; fails on HIGH/CRITICAL with a fix available. |
| SBOM | Syft | `build` job per service | Not a check, a record: what is in the image, so tomorrow's CVE can be answered in minutes. |
| Signing | Cosign (keyless) | `build` job per service | An image that did not come out of this pipeline. |
| Provenance | BuildKit + `attest-build-provenance` | `build` job | *How* it was built: commit, workflow, builder. The SLSA link. |
| Manifests and policy | conftest, Checkov, kubeconform, Kyverno | agent-gitops CI + cluster | A missing limit, a writable root filesystem, a `latest` tag, an unsigned image. |
| Runtime | Falco | agent-gitops `security/falco` | A shell inside a container, a write to `/usr`, a read of `/etc/shadow`. |

**SAST vs DAST, one line each.** SAST reads the source and tells you the code
looks dangerous; DAST runs the thing and tells you it behaves dangerously. SAST
is early and cheap but blind to configuration and runtime; DAST is late and real
but blind to the line of code at fault. Both, in separate jobs, because neither
one replaces the other.

### On a merge to `main`

```
sast ─┐
sca  ─┼─► build matrix (web, api, worker) ─► trivy ─► sbom ─► sign ─► attest ─┐
test ─┘                              └─► dast (api) ──────────────────────────┴─► bump-gitops
```

CI never touches the cluster. It writes a commit with the new image tags to
`agent-gitops`, ArgoCD notices, the cluster converges. That is the whole GitOps
idea in one arrow.

### Known limits, stated plainly

- Keyless verification needs a public package; Kyverno's `verifyImages` is
  `Audit` for that reason.
- The DAST scan is a passive baseline. It is a smoke test, not a penetration test.
- `pip-audit` has no severity model, so "direct vs transitive" is the split that
  maps onto "can I fix this today".
- Trivy `ignore-unfixed: true` will not fail on a CVE with no patch. A red build
  you cannot fix trains people to ignore red.

## Tests

```bash
make test    # 80 tests across three services, no cluster, no network
```

They cover: the probes (including Redis down), the metrics contract (route
templates, `/metrics` not instrumenting itself), the queue push, the worker's
success/failure/stuck paths, and the nginx config's upstream and 403 on metrics.

For the diagnosis agent (23 of them), with a fake Kubernetes client and a fake
model: the happy path, the model asking for a tool and the result being fed back,
a tool that errors, the round cap being hit and a conclusion forced, a write tool
name refused before it reaches the cluster, a namespace outside the allowlist,
the log-line cap, the rate limit returning 429, a cache hit that skips the model,
prose instead of JSON returning 502, a confidence outside 0-1 rejected, the JSON
schema being strict everywhere, and provider selection.

Fourteen more cover `GET /status`: the status rule for each state, a missing
source staying `unknown` instead of zero, no 5xx samples meaning zero errors,
the cache, the heartbeat thresholds, the budget arithmetic, and the endpoint
returning 200 with nothing working.

Five more run the real `InClusterClient` against `httpx.MockTransport`, which is
how the live path is tested without a cluster: that every request is a GET, that
`pods/log` is read as text rather than JSON, that `tailLines` is capped, that a
403 becomes the read-only message, and that a missing token is a clear
`ClusterUnavailable` rather than a crash at startup.

The web service has 16 tests of its own, because there is no Python in it: nginx
keeps its upstream and still refuses `/api/metrics`, the page loads nothing
off-origin, every service has a node in both diagram layouts, values start at
`unknown` and never at zero, a failed poll renders instead of throwing, and
nothing from the api is ever inserted as HTML.
