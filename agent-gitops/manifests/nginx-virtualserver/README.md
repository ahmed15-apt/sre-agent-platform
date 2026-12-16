# VirtualServer (NGINX Ingress Controller) - optional, alternative path

**What it is.** `VirtualServer` and `VirtualServerRoute` are custom resources of
the [NGINX Ingress Controller](https://github.com/nginxinc/kubernetes-ingress)
(the NGINX *Inc* controller, not the community `ingress-nginx` one). They are a
replacement for a standard `Ingress`, not an addition to it: the same routing
job, expressed in a richer schema.

**They need NGINX Ingress Controller installed.** Nothing else in this repo
installs it, and nothing else in this repo uses it:

```bash
helm repo add nginx-stable https://helm.nginx.com/stable
helm repo update
helm install nginx-ingress nginx-stable/nginx-ingress \
  --namespace nginx-ingress --create-namespace \
  --set controller.ingressClass.name=nginx \
  --set controller.ingressClass.create=true \
  --set controller.service.type=ClusterIP
```

**Use this instead of the standard Ingress, not alongside it.** Two ingress
controllers claiming the same host produce the kind of bug where a request
sometimes reaches the right backend and sometimes does not, and nothing in the
logs says why. The default path in this repo is the standard `Ingress` plus the
Gateway API `HTTPRoute`; to try this one, turn those off first:

```yaml
# environments/dev/values.yaml
ingress:
  enabled: false
gateway:
  enabled: false
```

then:

```bash
kubectl apply -f manifests/nginx-virtualserver/
curl -H 'Host: agent.dev.localhost' http://localhost/healthz
```

## What it shows that a plain Ingress cannot

| Feature | Plain Ingress | VirtualServer |
| --- | --- | --- |
| Path routing | yes | yes |
| Weighted traffic split between two Services | only through vendor annotations | first-class `splits` with weights |
| Active health checks on the upstream | no (readiness probes only) | yes, `healthCheck` per upstream |
| Return a synthetic response (403 on `/metrics`) | annotation | `action.return` |
| Split one virtual server across files | no | `VirtualServerRoute` delegation |

`virtualserver.yaml` sends `/api` through a 90/10 split between the `api` and
`api-canary` Services, returns 403 for `/api/metrics` (metrics are never
public), delegates `/v2` to `virtualserverroute.yaml`, and sends everything else
to the web tier.

`api-canary` is a real second release of the same chart with a different image
tag (see `environments/dev/api-canary.yaml` and the ApplicationSet), so the split
is between two actual versions, not two names for one Deployment.

## Why it is not the default here

It ties your routing manifests to one vendor's controller. Gateway API does the
same job with a standard that Traefik, Kong, Istio and Cilium all implement, so
the default path in this repo is `Ingress` (simple) plus `HTTPRoute` (portable).
This folder exists because you will meet NGINX Ingress Controller in real
clusters, and because `splits` and upstream `healthCheck` are genuinely useful.
