# The SLO maths, worked through

Everything here is implemented in `observability/rules/agent-slo-rules.yaml`.
This file explains *why* those numbers, so you can defend them in a review
instead of copying them.

## 1. Pick the SLI before the objective

An SLI is a ratio: good events divided by valid events. It has to be something a
user would notice, and it has to be measurable from data you already have.

| SLI | Good event | Valid event |
| --- | --- | --- |
| Availability | `/work` returned a non-5xx status | every `/work` request |
| Latency | `/work` answered in under 300 ms | every `/work` request |

Deliberate exclusions:

- **Probes are not users.** `/healthz` and `/readyz` are excluded. A failed
  readiness probe is a symptom, not a user-visible error, and including it would
  let a deployment's own probes burn the budget.
- **`/metrics` is not a user.** It is not even instrumented (see the middleware
  in `app/main.py`), because scrape traffic would skew every percentile.
- **4xx is not an outage.** A client sending a bad request is not the service
  failing. Only 5xx counts as a bad event.

## 2. Pick the objective from the budget you can afford

The objective is not "as close to 100% as possible". 100% means never deploy.
The objective is the point where the cost of more reliability exceeds the value.

Availability 99.5% over 30 days means an error budget of:

```
30 days = 43,200 minutes
0.5% of 43,200 = 216 minutes = 3h 36m of complete failure per 30 days
```

That is a service that may be fully down for three and a half hours a month, or
degraded for much longer. If that number makes you uncomfortable, the objective
is wrong, not the maths.

Latency 95% under 300 ms means 5% of requests may be slower than 300 ms. That is
a much looser budget, on purpose: tail latency is expensive to remove and 300 ms
is already a page that feels instant.

## 3. Burn rate

```
burn_rate = error_ratio / (1 - objective)
```

- burn rate 1.0 → the budget lasts exactly the 30-day window
- burn rate 2.0 → it lasts 15 days
- burn rate 14.4 → it lasts about 2 days, and 2% of it is gone in an hour

`14.4 = 30 days / (1 hour / 0.02)` — the standard fast-burn threshold: spending
2% of a 30-day budget in one hour.

## 4. Why two windows

A single-window alert forces a bad trade:

- **short window** (5m): fires fast, but a single blip fires it, and it clears
  before anyone looks
- **long window** (1h): precise, but stays firing for an hour after the incident
  is over

So require both. The long window decides *whether* this is real; the short window
decides *whether it is still happening*. The alert fires when both breach, and
clears when the short window drops back — usually minutes after the fix.

| Alert | Long | Short | Threshold | Budget | Action |
| --- | --- | --- | --- | --- | --- |
| Fast burn | 1h | 5m | 14.4 | 2% / 1h | page |
| Medium burn | 6h | 30m | 6 | 5% / 6h | page |
| Slow burn | 3d | 6h | 1 | 10% / 3d | ticket |

The three tiers exist because a 100% outage and a slow 1% bleed need different
humans at different hours. One threshold cannot serve both.

## 5. The error budget policy

The budget only works if it decides something in advance. Written down, agreed
before the incident:

- **Budget healthy (> 25% remaining):** ship normally.
- **Budget low (< 25%):** only changes that reduce risk; no new features without
  a review of the SLO impact.
- **Budget exhausted (< 0%):** feature work stops until the budget is positive.
  Reliability work takes priority, and the person who owns the service decides
  what that means.

Without this, an error budget is a dashboard nobody obeys.

## 6. What this does not cover

- **No multi-region SLO.** One cluster, one SLI. A real service needs a
  per-region SLI, because a global average hides a dead region.
- **No dependency SLO.** The service has one simulated dependency. In reality you
  would also measure the dependency's own SLI, so an outage there is attributed
  correctly instead of counting against you.
- **Retention.** Prometheus keeps 6h on this laptop. The 30-day budget panel and
  the 3d burn window need longer retention; raise `retention` in
  `observability/kube-prometheus-stack/values.yaml` to 30d to see them fill in.
