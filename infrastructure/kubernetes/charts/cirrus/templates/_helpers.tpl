{{/* S03-11 shared helpers. Every workload goes through these, so the rules live in one place. */}}

{{- define "cirrus.labels" -}}
app.kubernetes.io/name: {{ .component }}
app.kubernetes.io/instance: {{ .root.Release.Name }}
app.kubernetes.io/part-of: cirrus
app.kubernetes.io/managed-by: {{ .root.Release.Service }}
helm.sh/chart: {{ printf "%s-%s" .root.Chart.Name .root.Chart.Version }}
{{- end -}}

{{- define "cirrus.selector" -}}
app.kubernetes.io/name: {{ .component }}
app.kubernetes.io/instance: {{ .root.Release.Name }}
{{- end -}}

{{/* One reference name:tag@sha256:<64 hex>; anything else stops the render. */}}
{{- define "cirrus.image" -}}
{{- $ref := required (printf "%s: image is required (name:tag@sha256:<digest> from infrastructure/versions.toml)" .component) .image -}}
{{- if not (regexMatch "^[a-z0-9][a-z0-9._/-]*:[A-Za-z0-9._+-]+@sha256:[0-9a-f]{64}$" $ref) -}}
{{- fail (printf "%s: image %q must be name:tag@sha256:<64 hex>" .component $ref) -}}
{{- end -}}
{{- $ref -}}
{{- end -}}

{{/* nodeSelector and tolerations of a pool from .Values.pools. */}}
{{- define "cirrus.placement" -}}
{{- $pool := required (printf "%s: pool %q is not defined in .Values.pools" .component .pool) (get .root.Values.pools .pool) -}}
nodeSelector:
  {{- toYaml $pool.nodeSelector | nindent 2 }}
{{- with $pool.tolerations }}
tolerations:
  {{- toYaml . | nindent 2 }}
{{- end }}
{{- end -}}

{{/* Pods never receive a Kubernetes API credential: no workload talks to the API server. */}}
{{- define "cirrus.noApiCredential" -}}
automountServiceAccountToken: false
{{- end -}}

{{/* Container hardening. readOnlyRootFilesystem is true unless the caller passes writableRoot. */}}
{{- define "cirrus.containerSecurity" -}}
securityContext:
  allowPrivilegeEscalation: false
  privileged: false
  readOnlyRootFilesystem: {{ not .writableRoot }}
  runAsNonRoot: true
  capabilities:
    drop: [ALL]
{{- end -}}

{{- define "cirrus.podSecurity" -}}
securityContext:
  runAsNonRoot: true
  runAsUser: {{ .uid }}
  runAsGroup: {{ .gid | default .uid }}
  fsGroup: {{ .fsGroup | default .uid }}
  fsGroupChangePolicy: OnRootMismatch
  seccompProfile:
    type: RuntimeDefault
{{- end -}}

{{/*
Plain env plus secretKeyRef env. A plain variable whose name looks like a credential stops the
render: such a value belongs in a Secret, referenced through secretEnv.
*/}}
{{- /* credentialFiles: the in-memory folder the service reads, and the init container's script.
Each key is copied with umask 0377 (mode 0400) by the service user, so the copy is a regular,
single-link file the service owns, as its credential loaders require. */ -}}
{{- define "cirrus.credentialFileDir" -}}/run/cirrus/secrets{{- end -}}
{{- define "cirrus.installCredentialFiles" -}}
set -eu; umask 0377{{ range $env, $ref := . }}; rm -f /run/cirrus/secrets/{{ lower $env }}; cat /run/cirrus/secret-sources/{{ lower $env }}/value > /run/cirrus/secrets/{{ lower $env }}{{ end }}
{{- end -}}

{{- define "cirrus.postgresCaMount" -}}
- name: postgres-ca
  mountPath: /etc/cirrus/postgres-ca
  readOnly: true
{{- end -}}

{{- define "cirrus.postgresCaVolume" -}}
- name: postgres-ca
  configMap:
    name: {{ required "postgres.tls.caConfigMap is required with PostgreSQL TLS" .Values.postgres.tls.caConfigMap | quote }}
    items:
      - key: ca.crt
        path: ca.crt
{{- end -}}

{{- define "cirrus.postgresClientTlsEnv" -}}
- name: PGSSLMODE
  value: verify-full
- name: PGSSLROOTCERT
  value: /etc/cirrus/postgres-ca/ca.crt
- name: PGGSSENCMODE
  value: disable
{{- end -}}

{{- define "cirrus.env" -}}
{{- $component := .component -}}
{{- range $name, $value := .env }}
{{- if regexMatch "(?i)(password|passwd|secret|token|credential|api_?key|private_?key)" $name }}
{{- fail (printf "%s: env %s looks like a credential; reference a Secret through secretEnv" $component $name) }}
{{- end }}
- name: {{ $name }}
  value: {{ $value | toString | quote }}
{{- end }}
{{- range $name, $ref := .secretEnv }}
- name: {{ $name }}
  valueFrom:
    secretKeyRef:
      name: {{ required (printf "%s: secretEnv %s needs the Secret name" $component $name) $ref.name }}
      key: {{ required (printf "%s: secretEnv %s needs the Secret key" $component $name) $ref.key }}
{{- end }}
{{- end -}}
