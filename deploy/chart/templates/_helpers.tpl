{{- define "tickets.image" -}}
{{ .Values.image.repository }}:{{ required "image.tag is required" .Values.image.tag }}
{{- end }}

{{- define "tickets.labels" -}}
app.kubernetes.io/name: tickets
app.kubernetes.io/component: {{ .component }}
{{- end }}

{{- define "tickets.databaseEnv" -}}
- name: DB_PASSWORD
  valueFrom:
    secretKeyRef: {name: {{ .Values.postgres.passwordSecret }}, key: password}
- name: DATABASE_URL
  value: postgresql://tickets:$(DB_PASSWORD)@postgres:5432/tickets
{{- end }}

{{- define "tickets.podSecurity" -}}
runAsNonRoot: true
runAsUser: 10001
runAsGroup: 10001
seccompProfile: {type: RuntimeDefault}
{{- end }}

{{- define "tickets.containerSecurity" -}}
allowPrivilegeEscalation: false
readOnlyRootFilesystem: true
capabilities: {drop: [ALL]}
{{- end }}

{{/* Settings shared by the API and worker pods. */}}
{{- define "tickets.appPod" -}}
automountServiceAccountToken: false
securityContext: {{- include "tickets.podSecurity" . | nindent 2 }}
{{- with .Values.nodeSelector.app }}
nodeSelector: {{- toYaml . | nindent 2 }}
{{- end }}
topologySpreadConstraints:
  - maxSkew: 1
    topologyKey: kubernetes.io/hostname
    # Prefer different nodes, but still start when only one is left.
    whenUnsatisfiable: ScheduleAnyway
    matchLabelKeys: [pod-template-hash]
    labelSelector:
      matchLabels: {{- include "tickets.labels" . | nindent 8 }}
tolerations:
  - {key: node.kubernetes.io/not-ready, operator: Exists, effect: NoExecute, tolerationSeconds: 30}
  - {key: node.kubernetes.io/unreachable, operator: Exists, effect: NoExecute, tolerationSeconds: 30}
initContainers:
  - name: wait-for-schema
    image: {{ include "tickets.image" . }}
    args: [wait-for-schema]
    env: {{- include "tickets.databaseEnv" . | nindent 6 }}
    securityContext: {{- include "tickets.containerSecurity" . | nindent 6 }}
    resources:
      requests: {cpu: 50m, memory: 96Mi}
      limits: {cpu: "1", memory: 192Mi}
{{- end }}
