# SRE / platform engineering portfolio project

Two repositories. Together they are one thing: a small multi-service system,
deployed by GitOps, observed with real SLOs, and hardened along the whole supply
chain. Built to be read, run on a laptop, and explained in an interview.

```
browser -> web (nginx) -/api-> api (FastAPI) -LPUSH-> redis -BLPOP-> worker
                                                          |
                        Prometheus + Grafana + Loki <---- /metrics everywhere
```

| Repository | What is in it |
| --- | --- |
| `agent-platform/` | The application: three services, their Dockerfiles, tests, and one CI pipeline with a matrix |
| `agent-gitops/` | The platform: a Helm library chart plus three thin service charts, ArgoCD app-of-apps, Prometheus/Grafana/Loki, SLOs and burn-rate alerts, Kyverno/Falco/conftest, Kong, Terraform and Ansible |

## Read them in this order

1. `agent-platform/README.md` - the services, the metrics each one exports, and
   the security chain from commit to running pod.
2. `agent-gitops/README.md` - twelve stages, each runnable on its own:
   prerequisites, cluster, CRDs, ArgoCD, charts, routing, observability,
   logging, SLOs, security, Terraform, Ansible.

## Getting it running (the short version)

```bash
# 1. Push both repos to GitHub (the manifests point at
#    github.com/ahmed15-apt/agent-platform and .../agent-gitops; change the
#    repoURL in argocd/root-app.yaml if yours differ).
cd agent-platform && git remote add origin git@github.com:ahmed15-apt/agent-platform.git && git push -u origin main
cd ../agent-gitops && git remote add origin git@github.com:ahmed15-apt/agent-gitops.git && git push -u origin main

# 2. Build and push the images once, so the cluster has something to pull.
#    After that, CI does it on every merge.
cd ../agent-platform && make build-all && docker push ...

# 3. Bring the cluster up, stage by stage.
cd ../agent-gitops
./bootstrap/00-prereqs.sh
./bootstrap/01-cluster.sh        # k3d, or ./bootstrap/01-cluster.sh hetzner
./bootstrap/02-crds.sh
./bootstrap/03-argocd.sh
./bootstrap/04-verify.sh
```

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
- `yamllint` clean, `hadolint` clean, `gitleaks` finds nothing in either repo
- 28 tests across the three services (`make test`)

Not run here, because it needs a real cluster or a cloud account:

- ArgoCD syncing the two ApplicationSets, the HPA scaling, Prometheus scraping,
  Loki ingesting, Kong routing to the canary, Kyverno admitting pods, Falco
  loading its eBPF probe
- `terraform apply` against Hetzner (validated, never applied)

Both READMEs say this in the same words. A project that claims more than it does
is worse than a smaller one that does not.
