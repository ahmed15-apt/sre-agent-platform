# SRE / platform engineering portfolio project

One repository, two halves. Together they are one thing: a small multi-service
system, deployed by GitOps, observed with real SLOs, and hardened along the whole
supply chain. Built to be read, run on a laptop, and explained in an interview.

```
browser -> web (nginx) -/api-> api (FastAPI) -LPUSH-> redis -BLPOP-> worker
                                                          |
                        Prometheus + Grafana + Loki <---- /metrics everywhere
```

| Directory | What is in it |
| --- | --- |
| `agent-platform/` | The application: three services, their Dockerfiles, tests, and one CI pipeline with a matrix |
| `agent-gitops/` | The platform: a Helm library chart plus three thin service charts, ArgoCD app-of-apps, Prometheus/Grafana/Loki, SLOs and burn-rate alerts, Kyverno/Falco/conftest, Kong, Terraform and Ansible |

The split is by concern, not by checkout. Both halves sit side by side at the
root of one repository, on one branch, in one history: an image tag and the
values file that consumes it can be read, and reverted, together.

## Read them in this order

1. `agent-platform/README.md` - the services, the metrics each one exports, and
   the security chain from commit to running pod.
2. `agent-gitops/README.md` - twelve stages, each runnable on its own:
   prerequisites, cluster, CRDs, ArgoCD, charts, routing, observability,
   logging, SLOs, security, Terraform, Ansible.

## Getting it running (the short version)

```bash
# 1. Push the repository to GitHub. The manifests point at
#    github.com/ahmed15-apt/sre-agent-platform; change the repoURL in
#    argocd/root-app.yaml if yours differs.
git remote add origin git@github.com:ahmed15-apt/sre-agent-platform.git
git push -u origin main

# 2. Build and push the images once, so the cluster has something to pull.
#    After that, CI does it on every merge.
cd agent-platform && make build-all && docker push ...

# 3. Bring the cluster up, stage by stage. The stages live in the platform
#    half and expect to be run from there.
cd ../agent-gitops
./bootstrap/00-prereqs.sh
./bootstrap/01-cluster.sh        # k3d, or ./bootstrap/01-cluster.sh hetzner
./bootstrap/02-crds.sh
./bootstrap/03-argocd.sh
./bootstrap/04-verify.sh
```

One thing to know before stage 3. The ArgoCD manifests in `agent-gitops/argocd/`
were written when the platform had a repository of its own: every `repoURL`
names `agent-gitops`, and every `path` is relative to that repository's root.
Pointed at this repository as they stand, they look for the platform in a
directory that does not hold it, and stage 3 syncs nothing. They need the one
`repoURL` this repository actually has, and `agent-gitops/` in front of every
path. Until that is done, stages 0 to 2 are the part that runs.

## What is verified, and what is not

Verified locally and in CI, without a cluster:

- `helm lint` on all six charts; `helm template` for 12 service/environment
  combinations (75 objects), with the library chart resolved from
  `charts/agent-lib`
- `kubeconform` schema validation of every rendered manifest
- `conftest` + `opa test`: 1275 policy checks pass, and the deliberately broken
  manifest is rejected
- `promtool check rules`: 43 recording and alerting rules parse
- `terraform fmt` and `terraform validate` against the real provider registry
- `ansible-lint`: 0 failures on 11 files, production profile
- `yamllint` clean, `hadolint` clean, `gitleaks` finds nothing in the repository
- 28 tests across the three services (`make test`)

Not run here, because it needs a real cluster or a cloud account:

- ArgoCD syncing the two ApplicationSets, the HPA scaling, Prometheus scraping,
  Loki ingesting, Kong routing to the canary, Kyverno admitting pods, Falco
  loading its eBPF probe
- `terraform apply` against Hetzner (validated, never applied)

`agent-gitops/README.md` ends with the same appendix, in the same words. A
project that claims more than it does is worse than a smaller one that does not.
# SRE / platform engineering portfolio project

One repository, two halves. Together they are one thing: a small multi-service
system, deployed by GitOps, observed with real SLOs, and hardened along the whole
supply chain. Built to be read, run on a laptop, and explained in an interview.

```
browser -> web (nginx) -/api-> api (FastAPI) -LPUSH-> redis -BLPOP-> worker
                                                          |
                        Prometheus + Grafana + Loki <---- /metrics everywhere
```

| Directory | What is in it |
| --- | --- |
| `agent-platform/` | The application: three services, their Dockerfiles, tests, and one CI pipeline with a matrix |
| `agent-gitops/` | The platform: a Helm library chart plus three thin service charts, ArgoCD app-of-apps, Prometheus/Grafana/Loki, SLOs and burn-rate alerts, Kyverno/Falco/conftest, Kong, Terraform and Ansible |

The split is by concern, not by checkout. Both halves sit side by side at the
root of one repository, on one branch, in one history: an image tag and the
values file that consumes it can be read, and reverted, together.

## Read them in this order

1. `agent-platform/README.md` - the services, the metrics each one exports, and
   the security chain from commit to running pod.
2. `agent-gitops/README.md` - twelve stages, each runnable on its own:
   prerequisites, cluster, CRDs, ArgoCD, charts, routing, observability,
   logging, SLOs, security, Terraform, Ansible.

## Getting it running (the short version)

```bash
# 1. Push the repository to GitHub. The manifests point at
#    github.com/ahmed15-apt/sre-agent-platform; change the repoURL in
#    argocd/root-app.yaml if yours differs.
git remote add origin git@github.com:ahmed15-apt/sre-agent-platform.git
git push -u origin main

# 2. Build and push the images once, so the cluster has something to pull.
#    After that, CI does it on every merge.
cd agent-platform && make build-all && docker push ...

# 3. Bring the cluster up, stage by stage. The stages live in the platform
#    half and expect to be run from there.
cd ../agent-gitops
./bootstrap/00-prereqs.sh
./bootstrap/01-cluster.sh        # k3d, or ./bootstrap/01-cluster.sh hetzner
./bootstrap/02-crds.sh
./bootstrap/03-argocd.sh
./bootstrap/04-verify.sh
```

One thing to know before stage 3. The ArgoCD manifests in `agent-gitops/argocd/`
were written when the platform had a repository of its own: every `repoURL`
names `agent-gitops`, and every `path` is relative to that repository's root.
Pointed at this repository as they stand, they look for the platform in a
directory that does not hold it, and stage 3 syncs nothing. They need the one
`repoURL` this repository actually has, and `agent-gitops/` in front of every
path. Until that is done, stages 0 to 2 are the part that runs.

## What is verified, and what is not

Verified locally and in CI, without a cluster:

- `helm lint` on all six charts; `helm template` for 12 service/environment
  combinations (75 objects), with the library chart resolved from
  `charts/agent-lib`
- `kubeconform` schema validation of every rendered manifest
- `conftest` + `opa test`: 1275 policy checks pass, and the deliberately broken
  manifest is rejected
- `promtool check rules`: 43 recording and alerting rules parse
- `terraform fmt` and `terraform validate` against the real provider registry
- `ansible-lint`: 0 failures on 11 files, production profile
- `yamllint` clean, `hadolint` clean, `gitleaks` finds nothing in the repository
- 28 tests across the three services (`make test`)

Not run here, because it needs a real cluster or a cloud account:

- ArgoCD syncing the two ApplicationSets, the HPA scaling, Prometheus scraping,
  Loki ingesting, Kong routing to the canary, Kyverno admitting pods, Falco
  loading its eBPF probe
- `terraform apply` against Hetzner (validated, never applied)

`agent-gitops/README.md` ends with the same appendix, in the same words. A
project that claims more than it does is worse than a smaller one that does not.
