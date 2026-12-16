# Unit tests for the policy itself. Run with `opa test security/conftest/policy`.
# A policy with no tests is a policy nobody has ever checked.
package main

import rego.v1

good := {
	"kind": "Deployment",
	"metadata": {"name": "agent"},
	"spec": {"template": {"spec": {
		"automountServiceAccountToken": false,
		"securityContext": {"runAsNonRoot": true},
		"containers": [{
			"name": "agent",
			"image": "ghcr.io/ahmed15-apt/agent-service:1.2.3",
			"securityContext": {
				"allowPrivilegeEscalation": false,
				"readOnlyRootFilesystem": true,
				"capabilities": {"drop": ["ALL"]},
			},
			"resources": {
				"requests": {"cpu": "50m", "memory": "96Mi"},
				"limits": {"cpu": "500m", "memory": "256Mi"},
			},
			"livenessProbe": {"httpGet": {"path": "/healthz", "port": 8080}},
			"readinessProbe": {"httpGet": {"path": "/readyz", "port": 8080}},
		}],
	}}},
}

test_good_deployment_passes if {
	count(deny) == 0 with input as good
}

test_missing_limits_is_denied if {
	bad := json.patch(good, [{"op": "remove", "path": "/spec/template/spec/containers/0/resources/limits"}])
	count(deny) > 0 with input as bad
}

test_latest_tag_is_denied if {
	bad := json.patch(good, [{"op": "replace", "path": "/spec/template/spec/containers/0/image", "value": "ghcr.io/ahmed15-apt/agent-service:latest"}])
	denials := deny with input as bad
	some d in denials
	contains(d, ":latest")
}

test_root_pod_is_denied if {
	bad := json.patch(good, [{"op": "remove", "path": "/spec/template/spec/securityContext/runAsNonRoot"}])
	count(deny) > 0 with input as bad
}

test_writable_rootfs_is_denied if {
	bad := json.patch(good, [{"op": "replace", "path": "/spec/template/spec/containers/0/securityContext/readOnlyRootFilesystem", "value": false}])
	count(deny) > 0 with input as bad
}

test_missing_probe_is_denied if {
	bad := json.patch(good, [{"op": "remove", "path": "/spec/template/spec/containers/0/readinessProbe"}])
	count(deny) > 0 with input as bad
}

# --- the read-only exception ----------------------------------------------

tokenised := json.patch(good, [
	{"op": "replace", "path": "/spec/template/spec/automountServiceAccountToken", "value": true},
])

test_a_token_without_the_opt_in_annotation_is_denied if {
	count(deny) > 0 with input as tokenised
}

test_a_token_with_the_opt_in_annotation_passes if {
	opted_in := json.patch(tokenised, [
		{"op": "add", "path": "/spec/template/metadata", "value": {"annotations": {"agent-platform.io/read-only-rbac": "true"}}},
	])
	count(deny) == 0 with input as opted_in
}

read_only_role := {
	"kind": "Role",
	"metadata": {"name": "api-diagnose-readonly"},
	"rules": [
		{"apiGroups": [""], "resources": ["pods", "events", "services"], "verbs": ["get", "list", "watch"]},
		{"apiGroups": [""], "resources": ["pods/log"], "verbs": ["get"]},
	],
}

test_a_read_only_role_passes if {
	count(deny) == 0 with input as read_only_role
}

test_a_role_with_a_write_verb_is_denied if {
	bad := json.patch(read_only_role, [
		{"op": "replace", "path": "/rules/0/verbs", "value": ["get", "list", "watch", "delete"]},
	])
	count(deny) > 0 with input as bad
}

test_a_role_reading_secrets_is_denied if {
	bad := json.patch(read_only_role, [
		{"op": "replace", "path": "/rules/0/resources", "value": ["pods", "secrets"]},
	])
	count(deny) > 0 with input as bad
}

test_a_rolebinding_to_a_clusterrole_is_denied if {
	binding := {
		"kind": "RoleBinding",
		"metadata": {"name": "api-diagnose-readonly"},
		"roleRef": {"kind": "ClusterRole", "name": "cluster-admin"},
	}
	count(deny) > 0 with input as binding
}
