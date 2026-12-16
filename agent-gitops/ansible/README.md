# Ansible: prepare the host

Terraform creates a machine. Ansible makes it a cluster host. ArgoCD then owns
everything above the cluster, so nothing in this playbook knows what runs in
Kubernetes: no `kubectl apply`, no Helm install. That boundary is the point.

```
terraform apply  ->  ansible-playbook -i inventory.ini site.yml  ->  bootstrap/01-argocd.sh  ->  argocd/root-app.yaml
```

## Run it

```bash
ansible-galaxy collection install -r requirements.yml
cp inventory.example.ini inventory.ini      # edit the host
ansible-playbook -i inventory.ini site.yml --check --diff   # dry run
ansible-playbook -i inventory.ini site.yml
```

Dry-run against something disposable, not your laptop: the playbook edits
`sshd_config`, enables a firewall and installs packages. The
`[k3s_local]` group in `inventory.example.ini` shows the local-connection
option for a container or throwaway VM.

## What each role does, and why in that order

| Role | What it does | Why it is at that position |
| --- | --- | --- |
| `common` | base packages, timezone, chrony, admin user | Everything else assumes these exist and that the clock is right. A skewed clock breaks TLS and JWT validation. |
| `hardening` | unattended-upgrades, fail2ban, sshd, kernel sysctl | Before the machine is reachable. Hardening after opening ports is a race you lose. |
| `firewall` | ufw, deny incoming, allow 22/80/443/6443 | Deny first, then open only what the platform needs. |
| `docker` | Docker Engine from the official repo | Optional for k3s (it ships containerd). Needed to build images locally. |
| `k3s_prereqs` | swap off, `overlay` and `br_netfilter`, bridge sysctl | k3s assumes these and does not check them. Getting it wrong shows up later as a NetworkPolicy that silently does not work. |
| `k3s` | config, install, wait for Ready, fetch kubeconfig | One server. A single-node cluster is the right size for this platform. |
| `cli_tools` | kubectl, helm, argocd, k3d | Clients only. Nothing here changes the cluster. |

## Tags

```bash
ansible-playbook -i inventory.ini site.yml --tags k3s      # just the cluster
ansible-playbook -i inventory.ini site.yml --tags hardening
```

## Idempotence

Every task is written to be safe to run twice: `creates:` on the installer,
modules instead of shell, and handlers that only fire on change. If a second
run reports anything other than `ok`, that is a bug in the role.
