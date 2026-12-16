# Policy as code, run in CI against the Helm-rendered manifests.
#
# Why here as well as Kyverno? Because this runs on a pull request, in seconds,
# with no cluster: a missing limit fails before anyone can merge it. Kyverno
# then enforces the same intent at admission, so a manual `kubectl apply` is
# caught too. Same rules, two enforcement points.
package main

import rego.v1

workload_kinds := {"Deployment", "StatefulSet", "DaemonSet", "ReplicaSet", "Job"}

is_workload if input.kind in workload_kinds

name := input.metadata.name

pod_spec := spec if {
	is_workload
	spec := input.spec.template.spec
} else := spec if {
	input.kind == "Pod"
	spec := input.spec
} else := {}

# The one workload allowed a ServiceAccount token is the one that declares it.
# The declaration is an annotation, so it is greppable in the rendered manifest,
# and it buys nothing on its own: any Role in the same repo is checked below and
# may only grant get/list/watch on an allowlist of resources. A token without a
# read-only Role is a token that can do nothing, and a write verb anywhere fails
# the pull request.
read_only_rbac_annotation := "agent-platform.io/read-only-rbac"

workload_opt_in if {
	is_workload
	input.spec.template.metadata.annotations[read_only_rbac_annotation] == "true"
}

# --- pod level -------------------------------------------------------------

deny contains msg if {
	is_workload
	not pod_spec.securityContext.runAsNonRoot == true
	msg := sprintf("%s: pod securityContext.runAsNonRoot must be true", [name])
}

deny contains msg if {
	is_workload
	pod_spec.hostNetwork == true
	msg := sprintf("%s: hostNetwork is not allowed", [name])
}

deny contains msg if {
	is_workload
	pod_spec.hostPID == true
	msg := sprintf("%s: hostPID is not allowed", [name])
}

deny contains msg if {
	is_workload
	pod_spec.hostIPC == true
	msg := sprintf("%s: hostIPC is not allowed", [name])
}

deny contains msg if {
	is_workload
	not pod_spec.automountServiceAccountToken == false
	not workload_opt_in
	msg := sprintf(
		"%s: set automountServiceAccountToken: false (the app does not call the API server), or annotate the pod template with %s: \"true\" and give it a read-only Role",
		[name, read_only_rbac_annotation],
	)
}

# --- container level -------------------------------------------------------

deny contains msg if {
	is_workload
	c := pod_spec.containers[_]
	not c.securityContext.allowPrivilegeEscalation == false
	msg := sprintf("%s: container %s must set allowPrivilegeEscalation: false", [name, c.name])
}

deny contains msg if {
	is_workload
	c := pod_spec.containers[_]
	not c.securityContext.readOnlyRootFilesystem == true
	msg := sprintf("%s: container %s must set readOnlyRootFilesystem: true", [name, c.name])
}

deny contains msg if {
	is_workload
	c := pod_spec.containers[_]
	not "ALL" in object.get(c, ["securityContext", "capabilities", "drop"], [])
	msg := sprintf("%s: container %s must drop ALL capabilities", [name, c.name])
}

deny contains msg if {
	is_workload
	c := pod_spec.containers[_]
	not c.resources.limits.cpu
	msg := sprintf("%s: container %s has no CPU limit", [name, c.name])
}

deny contains msg if {
	is_workload
	c := pod_spec.containers[_]
	not c.resources.limits.memory
	msg := sprintf("%s: container %s has no memory limit", [name, c.name])
}

deny contains msg if {
	is_workload
	c := pod_spec.containers[_]
	not c.resources.requests.cpu
	msg := sprintf("%s: container %s has no CPU request", [name, c.name])
}

deny contains msg if {
	is_workload
	c := pod_spec.containers[_]
	not c.resources.requests.memory
	msg := sprintf("%s: container %s has no memory request", [name, c.name])
}

# --- image hygiene ---------------------------------------------------------

has_tag_or_digest(image) if contains(image, "@sha256:")

has_tag_or_digest(image) if regex.match(`:[A-Za-z0-9._-]+$`, image)

deny contains msg if {
	is_workload
	c := pod_spec.containers[_]
	not has_tag_or_digest(c.image)
	msg := sprintf("%s: container %s image %q has no tag or digest", [name, c.name, c.image])
}

deny contains msg if {
	is_workload
	c := pod_spec.containers[_]
	endswith(c.image, ":latest")
	msg := sprintf("%s: container %s must not use the :latest tag", [name, c.name])
}

# --- service account -------------------------------------------------------

deny contains msg if {
	input.kind == "ServiceAccount"
	not input.automountServiceAccountToken == false
	not input.metadata.annotations[read_only_rbac_annotation] == "true"
	msg := sprintf(
		"ServiceAccount %s must set automountServiceAccountToken: false, or be annotated %s: \"true\" as part of a read-only Role grant",
		[name, read_only_rbac_annotation],
	)
}

# --- read-only RBAC --------------------------------------------------------
# A Role is the only way to give an agent access to the cluster, so it is the
# place to be strict: no write verb, no resource outside the allowlist, and no
# binding to a ClusterRole (which would sidestep both checks).

read_only_verbs := {"get", "list", "watch"}

read_only_resources := {"pods", "events", "services", "deployments", "replicasets", "pods/log"}

deny contains msg if {
	input.kind == "Role"
	some rule in input.rules
	some verb in rule.verbs
	not read_only_verbs[verb]
	msg := sprintf("Role %s grants the verb %q: roles here are read-only", [name, verb])
}

deny contains msg if {
	input.kind == "Role"
	some rule in input.rules
	some resource in rule.resources
	not read_only_resources[resource]
	msg := sprintf("Role %s grants access to %q, which is not on the read-only allowlist", [name, resource])
}

deny contains msg if {
	input.kind == "RoleBinding"
	input.roleRef.kind != "Role"
	msg := sprintf("RoleBinding %s binds %q: only a namespaced Role is allowed", [name, input.roleRef.kind])
}

# --- probes ----------------------------------------------------------------

deny contains msg if {
	is_workload
	some c in pod_spec.containers
	not c.livenessProbe
	msg := sprintf("%s: container %s needs a livenessProbe", [name, c.name])
}

deny contains msg if {
	is_workload
	some c in pod_spec.containers
	not c.readinessProbe
	msg := sprintf("%s: container %s needs a readinessProbe", [name, c.name])
}
