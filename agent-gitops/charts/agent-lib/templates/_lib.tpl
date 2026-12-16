{{/* Shared building blocks. Every template takes (dict "root" $ "values" .Values). */}}

{{- define "agent-lib.name" -}}
{{- $v := .values -}}
{{- default .root.Chart.Name $v.nameOverride | trunc 63 | trimSuffix "-" -}}
{{- end }}

{{- define "agent-lib.fullname" -}}
{{- $v := .values -}}
{{- if $v.fullnameOverride -}}
{{- $v.fullnameOverride | trunc 63 | trimSuffix "-" -}}
{{- else if contains (include "agent-lib.name" .) .root.Release.Name -}}
{{- .root.Release.Name | trunc 63 | trimSuffix "-" -}}
{{- else -}}
{{- printf "%s-%s" .root.Release.Name (include "agent-lib.name" .) | trunc 63 | trimSuffix "-" -}}
{{- end -}}
{{- end }}

{{- define "agent-lib.selectorLabels" -}}
app.kubernetes.io/name: {{ include "agent-lib.name" . }}
app.kubernetes.io/instance: {{ .root.Release.Name }}
{{- end }}

{{- define "agent-lib.labels" -}}
helm.sh/chart: {{ printf "%s-%s" .root.Chart.Name .root.Chart.Version | replace "+" "_" | trunc 63 | trimSuffix "-" }}
{{ include "agent-lib.selectorLabels" . }}
app.kubernetes.io/version: {{ .root.Chart.AppVersion | quote }}
app.kubernetes.io/managed-by: {{ .root.Release.Service }}
app.kubernetes.io/part-of: agent-platform
{{- end }}

{{- define "agent-lib.serviceAccountName" -}}
{{- $v := .values -}}
{{- if $v.serviceAccount.create -}}
{{- default (include "agent-lib.fullname" .) $v.serviceAccount.name -}}
{{- else -}}
{{- default "default" $v.serviceAccount.name -}}
{{- end -}}
{{- end }}

{{- define "agent-lib.image" -}}
{{- $i := .values.image -}}
{{- if $i.digest -}}
{{- printf "%s@%s" $i.repository $i.digest -}}
{{- else -}}
{{- printf "%s:%s" $i.repository ($i.tag | default .root.Chart.AppVersion) -}}
{{- end -}}
{{- end }}

{{- define "agent-lib.secretName" -}}
{{- $v := .values -}}
{{- if $v.secret.existingSecret }}{{ $v.secret.existingSecret }}{{ else }}{{ include "agent-lib.fullname" . }}{{ end }}
{{- end }}

{{/* ------------------------------------------------------------- workload -- */}}
{{- define "agent-lib.serviceAccount" -}}
{{- if .values.serviceAccount.create }}
apiVersion: v1
kind: ServiceAccount
metadata:
  name: {{ include "agent-lib.serviceAccountName" . }}
  labels:
    {{- include "agent-lib.labels" . | nindent 4 }}
  {{- with .values.serviceAccount.annotations }}
  annotations:
    {{- toYaml . | nindent 4 }}
  {{- end }}
# No token: none of these services call the Kubernetes API, and no Role is
# created for them either. That is the least privilege that exists.
automountServiceAccountToken: {{ .values.serviceAccount.automount }}
{{- end }}
{{- end }}

{{- define "agent-lib.configMap" -}}
apiVersion: v1
kind: ConfigMap
metadata:
  name: {{ include "agent-lib.fullname" . }}
  labels:
    {{- include "agent-lib.labels" . | nindent 4 }}
data:
  {{- range $k, $val := .values.env }}
  {{ $k }}: {{ $val | quote }}
  {{- end }}
  SERVICE_VERSION: {{ .root.Chart.AppVersion | quote }}
{{- end }}

{{- define "agent-lib.deployment" -}}
apiVersion: apps/v1
kind: Deployment
metadata:
  name: {{ include "agent-lib.fullname" . }}
  labels:
    {{- include "agent-lib.labels" . | nindent 4 }}
spec:
  {{- if not .values.autoscaling.enabled }}
  replicas: {{ .values.replicaCount }}
  {{- end }}
  revisionHistoryLimit: 3
  strategy:
    type: RollingUpdate
    rollingUpdate:
      maxUnavailable: 0
      maxSurge: 1
  selector:
    matchLabels:
      {{- include "agent-lib.selectorLabels" . | nindent 6 }}
  template:
    metadata:
      annotations:
        checksum/config: {{ include "agent-lib.configMap" . | sha256sum }}
        {{- with .values.podAnnotations }}
        {{- toYaml . | nindent 8 }}
        {{- end }}
      labels:
        {{- include "agent-lib.selectorLabels" . | nindent 8 }}
        {{- with .values.podLabels }}
        {{- toYaml . | nindent 8 }}
        {{- end }}
    spec:
      serviceAccountName: {{ include "agent-lib.serviceAccountName" . }}
      automountServiceAccountToken: {{ .values.serviceAccount.automount }}
      securityContext:
        {{- toYaml .values.podSecurityContext | nindent 8 }}
      terminationGracePeriodSeconds: {{ .values.terminationGracePeriodSeconds }}
      {{- if .values.podAntiAffinity.enabled }}
      affinity:
        podAntiAffinity:
          preferredDuringSchedulingIgnoredDuringExecution:
            - weight: {{ .values.podAntiAffinity.weight }}
              podAffinityTerm:
                topologyKey: {{ .values.podAntiAffinity.topologyKey }}
                labelSelector:
                  matchLabels:
                    {{- include "agent-lib.selectorLabels" . | nindent 20 }}
      {{- end }}
      containers:
        - name: {{ .root.Chart.Name }}
          image: {{ include "agent-lib.image" . | quote }}
          imagePullPolicy: {{ .values.image.pullPolicy }}
          {{- with .values.command }}
          command:
            {{- toYaml . | nindent 12 }}
          {{- end }}
          {{- with .values.args }}
          args:
            {{- toYaml . | nindent 12 }}
          {{- end }}
          securityContext:
            {{- toYaml .values.securityContext | nindent 12 }}
          ports:
            - name: {{ .values.service.portName }}
              containerPort: {{ .values.containerPort }}
              protocol: TCP
            {{- with .values.extraPorts }}
            {{- toYaml . | nindent 12 }}
            {{- end }}
          envFrom:
            - configMapRef:
                name: {{ include "agent-lib.fullname" . }}
            - secretRef:
                name: {{ include "agent-lib.secretName" . }}
                optional: true
          {{- if .values.probes.startup.enabled }}
          startupProbe:
            httpGet:
              path: {{ .values.probes.startup.path }}
              port: {{ .values.probes.startup.port | default .values.service.portName }}
            failureThreshold: {{ .values.probes.startup.failureThreshold }}
            periodSeconds: {{ .values.probes.startup.periodSeconds }}
          {{- end }}
          {{- if .values.probes.liveness.enabled }}
          livenessProbe:
            httpGet:
              path: {{ .values.probes.liveness.path }}
              port: {{ .values.probes.liveness.port | default .values.service.portName }}
            periodSeconds: {{ .values.probes.liveness.periodSeconds }}
            timeoutSeconds: {{ .values.probes.liveness.timeoutSeconds }}
            failureThreshold: {{ .values.probes.liveness.failureThreshold }}
          {{- end }}
          {{- if .values.probes.readiness.enabled }}
          readinessProbe:
            httpGet:
              path: {{ .values.probes.readiness.path }}
              port: {{ .values.probes.readiness.port | default .values.service.portName }}
            periodSeconds: {{ .values.probes.readiness.periodSeconds }}
            timeoutSeconds: {{ .values.probes.readiness.timeoutSeconds }}
            failureThreshold: {{ .values.probes.readiness.failureThreshold }}
          {{- end }}
          resources:
            {{- toYaml .values.resources | nindent 12 }}
          lifecycle:
            preStop:
              exec:
                command: ["sleep", {{ .values.preStopSleepSeconds | quote }}]
          {{- if or .values.volumeMounts .values.extraContainers }}
          volumeMounts:
            {{- with .values.volumeMounts }}
            {{- toYaml . | nindent 12 }}
            {{- end }}
          {{- end }}
        {{- with .values.extraContainers }}
        {{- toYaml . | nindent 8 }}
        {{- end }}
      {{- if .values.volumes }}
      volumes:
        {{- toYaml .values.volumes | nindent 8 }}
      {{- end }}
{{- end }}

{{- define "agent-lib.service" -}}
{{- if .values.service.enabled }}
apiVersion: v1
kind: Service
metadata:
  name: {{ include "agent-lib.fullname" . }}
  labels:
    {{- include "agent-lib.labels" . | nindent 4 }}
spec:
  type: {{ .values.service.type }}
  ports:
    - name: {{ .values.service.portName }}
      port: {{ .values.service.port }}
      targetPort: {{ .values.service.portName }}
      protocol: TCP
  selector:
    {{- include "agent-lib.selectorLabels" . | nindent 4 }}
{{- end }}
{{- end }}

{{/* -------------------------------------------------------------- scaling -- */}}
{{- define "agent-lib.hpa" -}}
{{- if .values.autoscaling.enabled }}
apiVersion: autoscaling/v2
kind: HorizontalPodAutoscaler
metadata:
  name: {{ include "agent-lib.fullname" . }}
  labels:
    {{- include "agent-lib.labels" . | nindent 4 }}
spec:
  scaleTargetRef:
    apiVersion: apps/v1
    kind: Deployment
    name: {{ include "agent-lib.fullname" . }}
  minReplicas: {{ .values.autoscaling.minReplicas }}
  maxReplicas: {{ .values.autoscaling.maxReplicas }}
  metrics:
    - type: Resource
      resource:
        name: cpu
        target:
          type: Utilization
          averageUtilization: {{ .values.autoscaling.targetCPUUtilizationPercentage }}
  behavior:
    {{- toYaml .values.autoscaling.behavior | nindent 4 }}
{{- end }}
{{- end }}

{{- define "agent-lib.pdb" -}}
{{- if .values.pdb.enabled }}
apiVersion: policy/v1
kind: PodDisruptionBudget
metadata:
  name: {{ include "agent-lib.fullname" . }}
  labels:
    {{- include "agent-lib.labels" . | nindent 4 }}
spec:
  minAvailable: {{ .values.pdb.minAvailable }}
  selector:
    matchLabels:
      {{- include "agent-lib.selectorLabels" . | nindent 6 }}
{{- end }}
{{- end }}

{{/* --------------------------------------------------------- observability -- */}}
{{- define "agent-lib.serviceMonitor" -}}
{{- if .values.serviceMonitor.enabled }}
apiVersion: monitoring.coreos.com/v1
kind: ServiceMonitor
metadata:
  name: {{ include "agent-lib.fullname" . }}
  labels:
    {{- include "agent-lib.labels" . | nindent 4 }}
    release: kube-prometheus-stack
spec:
  selector:
    matchLabels:
      {{- include "agent-lib.selectorLabels" . | nindent 6 }}
  namespaceSelector:
    matchNames:
      - {{ .root.Release.Namespace }}
  endpoints:
    - port: {{ .values.serviceMonitor.port }}
      path: {{ .values.serviceMonitor.path }}
      interval: {{ .values.serviceMonitor.interval }}
      scrapeTimeout: {{ .values.serviceMonitor.scrapeTimeout }}
{{- end }}
{{- end }}

{{/* -------------------------------------------------------------- network --- */}}
{{- define "agent-lib.networkPolicy" -}}
{{- if .values.networkPolicy.enabled }}
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata:
  name: {{ include "agent-lib.fullname" . }}-default-deny
  labels:
    {{- include "agent-lib.labels" . | nindent 4 }}
spec:
  podSelector:
    matchLabels:
      {{- include "agent-lib.selectorLabels" . | nindent 6 }}
  policyTypes: [Ingress, Egress]
---
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata:
  name: {{ include "agent-lib.fullname" . }}-allow
  labels:
    {{- include "agent-lib.labels" . | nindent 4 }}
spec:
  podSelector:
    matchLabels:
      {{- include "agent-lib.selectorLabels" . | nindent 6 }}
  policyTypes: [Ingress, Egress]
  ingress:
    - from:
        {{- if .values.networkPolicy.allowSameNamespace }}
        # Pods in this namespace (web -> api) do not need a namespace label.
        - podSelector: {}
        {{- end }}
        {{- range .values.networkPolicy.ingressFromNamespaces }}
        - namespaceSelector:
            matchLabels:
              kubernetes.io/metadata.name: {{ . }}
        {{- end }}
      ports:
        - protocol: TCP
          port: {{ .values.containerPort }}
        {{- range .values.networkPolicy.extraIngressPorts }}
        - protocol: TCP
          port: {{ . }}
        {{- end }}
  egress:
    {{- if .values.networkPolicy.egress.allowDNS }}
    - to:
        - namespaceSelector:
            matchLabels:
              kubernetes.io/metadata.name: kube-system
      ports:
        - protocol: UDP
          port: 53
        - protocol: TCP
          port: 53
    {{- end }}
    {{- range .values.networkPolicy.egress.toPods }}
    - to:
        - podSelector:
            matchLabels:
              {{- toYaml .selector | nindent 14 }}
      ports:
        {{- toYaml .ports | nindent 8 }}
    {{- end }}
{{- end }}
{{- end }}
