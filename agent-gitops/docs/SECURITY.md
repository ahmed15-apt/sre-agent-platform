# Security: the chain, and what each link actually stops

The premise: a control you cannot explain in one sentence is a control you will
disable at 2am. Each section below says what the thing stops, what it does not
stop, and where the config lives.

## The layers

```
code ────────► image ────────► manifest ────────► admission ────────► runtime
SAST/DAST      Trivy/Syft      conftest/Checkov   Kyverno + PSS       Falco
gitleaks       Cosign          kubeconform        NetworkPolicy
pip-audit      provenance
```

Each layer catches what the previous one cannot:

| Layer | Catches | Cannot catch |
| --- | --- | --- |
| Source | a vulnerability you wrote | a vulnerable dependency |
| Image | a vulnerable dependency, a bad base image | a bad deployment manifest |
| Manifest | a privileged pod, a missing limit | an image built elsewhere |
| Admission | a `kubectl apply` that skipped CI | a compromised running pod |
| Runtime | a shell inside the container | anything that already happened |

## Threat model, briefly

What this project actually defends against, in order of how likely it is:

1. **A leaked credential in git.** The most common real incident. gitleaks at
   commit time and in CI, with a narrow allowlist.
2. **A vulnerable dependency.** pip-audit fails the build on direct
   dependencies; Dependabot opens the PR.
3. **A misconfigured workload.** Missing limits, root containers, `latest` tags.
   conftest on the pull request, Kyverno at admission, PSS as the backstop.
4. **A tampered image.** Cosign keyless signing in CI, Kyverno `verifyImages`
   (Audit today, Enforce once the package is public).
5. **A compromised container.** Read-only root filesystem, no service account
   token, default-deny egress, Falco rules for a shell or a credential read.
6. **An AI agent talked into changing the cluster.** The diagnosis agent is the
   one workload with a token, so it is the one worth thinking about: read-only
   RBAC, a closed tool allowlist in code, no access to Secrets, and a metric for
   every refused tool call.

What it does not defend against: a compromised CI account, a malicious
maintainer, or a supply-chain attack on the base image. Those need hardware
attestation and a much bigger budget. Saying so is part of the design.

## The diagnosis agent: why it cannot break anything

`POST /diagnose` lets a model decide which reads to make. That is a new kind of
risk for this platform, and it is handled with two layers that do not depend on
each other.

**Layer 1: the API server refuses writes.** `charts/api/templates/rbac.yaml`
grants `get`, `list`, `watch` on pods, events and services, `get`, `list`,
`watch` on deployments and replicasets, and `get` on `pods/log`. That is the
whole Role. There is no `create`, `update`, `patch`, `delete`, `deletecollection`,
`exec` or `scale` anywhere in it, and no cluster-scoped binding.

What it deliberately cannot read, and the reason each one matters:

| Not granted | Why it is the interesting omission |
| --- | --- |
| `secrets` | A read-only agent that can read Secrets can exfiltrate the model API key. "Read-only" would be a lie. |
| `configmaps` | Not needed: the pod's own configuration arrives as environment variables. |
| `pods/exec` | Exec is a shell, and a shell is a write. |
| `deployments/scale` | Scaling is a write. |
| `serviceaccounts`, `roles`, `rolebindings` | An agent that can read RBAC can map the way out. |

**Layer 2: the code cannot form the request.** `app/diagnose/tools.py` has a
closed allowlist of six reads and a dict lookup for dispatch. A name that is not
in it is refused before any HTTP request exists. A name containing a write verb
is refused with a different message, so the log and the metric can tell "the
model hallucinated" from "the model tried to delete a pod".

Both layers are tested. The unit tests assert a refused `delete_pod` never
reaches the cluster client; `kubectl auth can-i` in Stage 12 of the README is
how you check the Role without trusting the tests.

**What this does not solve.** A model can still be wrong: it can name the wrong
root cause, or cite evidence that does not support it. That is why every fact in
the answer carries the tool call that produced it, why `confidence` is a required
field, and why the agent suggests actions instead of taking them. The failure
mode is a bad paragraph a human rejects, not a change nobody approved.

## The decisions worth arguing about

**Pod Security Standards instead of only Kyverno.** PSS is built into the API
server, so it costs nothing and cannot be uninstalled by deleting a controller.
Kyverno then adds what PSS does not check: limits, tags, signatures. Two layers,
each doing what it is good at.

**Kyverno signature verification is Audit.** Keyless verification calls Fulcio
and Rekor and reads the image's signature from the registry. On a laptop with a
private GHCR package that fails, and `Enforce` would block every pod. The honest
setting is Audit with a note, not Enforce that nobody can satisfy.

**The monitoring namespace is not `restricted`.** node-exporter needs
`hostNetwork`, Alloy needs root to read `/var/log/pods`, Falco needs a privileged
DaemonSet. Enforcing restricted there would break observability to satisfy a
checkbox. The restriction goes where it belongs: the workload namespaces.

**No Role or RoleBinding for the app.** The app never calls the API server, and
its ServiceAccount token is not mounted. The least privilege available is not a
narrower Role, it is no credential at all.

**Secrets, three ways, in order of preference.** External Secrets (pulled at sync
time, nothing in git) → Sealed Secrets (encrypted, safe to commit) → a literal
Secret for dev only. The Deployment mounts the Secret with `optional: true`, so a
pod starts before the secret exists; that is what makes External Secrets work
without an ordering problem.

## The exercises that make it real

```bash
# PSS refuses a root pod at the API server, before Kyverno sees it
kubectl -n agent-dev run bad --image=nginx --overrides='{"spec":{"containers":[{"name":"b","image":"nginx","securityContext":{"runAsUser":0}}]}}'

# Kyverno refuses a pod with no limits
kubectl -n agent-dev run bad2 --image=nginx --dry-run=server -o yaml

# conftest fails the pull request for the same reason
conftest test --policy security/conftest/policy security/conftest/examples/bad-deployment.yaml

# Falco sees a shell in the container (if Falco is running)
kubectl -n agent-dev exec deploy/api -- sh -c 'echo hi'
kubectl -n falco logs ds/falco | grep -i shell
```
