# Runbook

One section per alert, in the order the alerting rules define them. Each one is
written for the person who gets woken up, not for the person who wrote the code.

Before anything else, three commands:

```bash
kubectl -n agent-dev get pods
kubectl -n agent-dev get events --sort-by=.lastTimestamp | tail -20
kubectl -n argocd get applications
```

---

## AgentAvailabilityBurnRateCritical (1h + 5m burn > 14.4)

**What it means.** 2% of the 30-day error budget burned in the last hour. At this
rate the budget is gone in about two days.

**First question: what changed?** In order of likelihood:

```bash
# 1. A deploy in the last hour
kubectl -n agent-dev rollout history deploy/api
argocd app history api-dev

# 2. Which routes and statuses are failing
#    (Prometheus, or the dashboard's error panel)
sum by (route, status) (rate(http_requests_total{status=~"5.."}[5m]))

# 3. Is it the app or its dependency?
kubectl -n agent-dev exec deploy/api -- python -c \
  "import urllib.request;print(urllib.request.urlopen('http://127.0.0.1:8080/readyz').read())"
```

**If it started with a deploy:** roll back first, diagnose second.

```bash
argocd app rollback api-dev
# or, in git: revert the bump commit and let ArgoCD sync
```

**If readiness is failing while liveness is fine:** the pod is correctly removed
from the Service, so the errors are coming from somewhere else (a dependency
shared by all replicas). Check the dependency, not the app.

**Do not** raise the objective to make the alert stop. That is spending the
budget by redefining it, and it is the one thing an SLO exists to prevent.

---

## AgentAvailabilityBurnRateHigh (6h + 30m burn > 6)

Same as above but slower: 5% of the budget in six hours. Usually a partial
failure — one replica bad, one dependency flaky, one route broken while others
are fine.

```bash
# per-pod error rate: is it one replica or all of them?
sum by (pod) (rate(http_requests_total{status=~"5.."}[5m]))
```

One pod failing points at that pod (an evicted node, a bad image on one
revision, a resource limit). All pods failing points at a shared dependency or a
config change.

---

## AgentAvailabilityBurnRateSlow (3d + 6h burn > 1)

A ticket, not a page. 10% of the budget over three days. This is the alert that
catches slow rot: a retry storm, a leak, a dependency that degrades at peak.

```bash
# error rate by hour over the last 3 days: is it time-of-day shaped?
sum by (route) (rate(http_requests_total{status=~"5.."}[1h]))
```

Look at it next to traffic. A steady 1% error rate that only appears above 50
req/s is a capacity problem wearing an error-rate costume.

---

## AgentLatencyBurnRateCritical

The service is up and returning 200s, just slowly. Two usual causes:

```bash
# 1. CPU throttling: a limit too low looks exactly like a slow app
sum by (pod) (rate(container_cpu_cfs_throttled_periods_total[5m]))
  / sum by (pod) (rate(container_cpu_cfs_periods_total[5m]))

# 2. The dependency got slower
histogram_quantile(0.95, sum by (le) (rate(agent_work_duration_seconds_bucket[5m])))
```

If throttling is above ~10%, raise the CPU limit before reading any code. If the
work duration itself is up, the problem is downstream.

---

## AgentErrorBudgetExhausted

The policy in `docs/SLO.md` takes over: feature work stops until the budget is
positive again. Announce it, pick the reliability work, and put the decision in
the incident notes. The alert is doing its job.

---

## AgentDown

Every target in the namespace failed to scrape. In order:

```bash
kubectl -n agent-dev get pods -o wide          # are they running?
kubectl -n agent-dev describe pod <pod>        # ImagePullBackOff? OOMKilled?
kubectl -n agent-dev get networkpolicy          # did someone add a deny rule?
kubectl -n monitoring get servicemonitor        # did the ServiceMonitor disappear?
```

A NetworkPolicy that forgets the monitoring namespace produces exactly this
alert: the pods are healthy, Prometheus just cannot reach them. `up == 0` for
every pod at once is almost never the application.

---

## AgentNoTraffic

No business requests for 30 minutes. Either the load generator stopped, or
nothing is routing to the service. Check the ingress before the app:

```bash
kubectl -n agent-dev get ingress,httproute
curl -H 'Host: agent.dev.localhost' http://localhost/healthz
```

This is the alert that stops a green dashboard from lying: with no traffic, every
SLI is perfect.

---

## When you are done

1. Write down what happened, in the incident note, while it is fresh.
2. Ask whether an alert should have fired earlier. If yes, the SLO needs a new
   tier, not a new dashboard.
3. If a runbook step was wrong, fix the runbook in the same pull request as the
   fix. A runbook that is wrong once is a runbook nobody reads twice.
