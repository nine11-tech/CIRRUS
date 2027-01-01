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

{{/* S03-23 (#60): "true" when the opt-in HA data tier is on (ha.enabled), else empty. */}}
{{- define "cirrus.ha" -}}
{{- if ($.Values.ha | default dict).enabled -}}true{{- end -}}
{{- end -}}

{{/* HA: the comma-separated TLS bootstrap list of every broker pod, <pod>.cirrus-kafka.<ns>...:9092. */}}
{{- define "cirrus.kafkaHaBootstrap" -}}
{{- $brokers := list -}}
{{- range $i := until (int $.Values.ha.kafka.replicas) -}}
{{- $brokers = append $brokers (printf "cirrus-kafka-%d.cirrus-kafka.%s.svc.cluster.local:9092" $i $.Release.Namespace) -}}
{{- end -}}
{{- join "," $brokers -}}
{{- end -}}

{{/* S03-23: "true" unless HA is on and its declared writer is fenced. While it is, there is no
writer to run the PostgreSQL release Jobs against, so they are not rendered and a fencing
`helm upgrade` never waits on them. */}}
{{- define "cirrus.postgresWriterUp" -}}
{{- if not (include "cirrus.ha" .) -}}true{{- else if not (has .Values.ha.postgres.writer .Values.ha.postgres.fenced) -}}true{{- end -}}
{{- end -}}

{{/* S03-23 (#212 review): refuse a change of the declared PostgreSQL writer that the operator has not
confirmed. After a failover the former writer still holds its old data without standby.signal, so
the pods cannot tell it from the writer: values that lose ha.postgres.writer would start it as the
writer on stale data and refuse the promoted member. Only the live cluster knows which member the
writer is, so this compares the live Service cirrus-postgres (.live, from lookup: empty when there is
none, as with `helm template`) with the declared writer (.writer). A change goes through only with
.confirm (ha.postgres.confirmWriterChange) set to exactly "<live writer> to <declared writer>"; a
confirmation while the live Service already selects the declared writer is refused too, so it cannot
stay in a values file and confirm a later change. With no live Service (a fresh install, `helm
template`, `helm lint`) there is nothing to compare and nothing is refused. Prints nothing.
scripts/checks/k8s_render.py runs this helper on cases (WRITER_CHANGE_CASES) and checks that
postgres-ha.yaml calls it before any object. */}}
{{- define "cirrus.postgresWriterChange" -}}
{{- $confirm := .confirm | default "" -}}
{{- $live := "" -}}
{{- if .live -}}
{{- $live = get (dig "spec" "selector" (dict) .live) "app.kubernetes.io/name" | default "" -}}
{{- if not $live -}}
{{- fail "ha.postgres: the live Service cirrus-postgres selects no member by app.kubernetes.io/name, so the writer it routes to is unknown; check it by hand before any upgrade (README \"HA data tier\")" -}}
{{- end -}}
{{- end -}}
{{- if and $live (ne $live .writer) -}}
{{- $want := printf "%s to %s" $live .writer -}}
{{- if ne $confirm $want -}}
{{- fail (printf "ha.postgres: the live Service cirrus-postgres selects %s as the writer, but these values declare %s. If %s was promoted (README \"Fence and promote\", step 3), set ha.postgres.confirmWriterChange to %q for this upgrade only; otherwise these values have lost the declared writer: set ha.postgres.writer to %s" $live .writer .writer $want $live) -}}
{{- end -}}
{{- else if and $live $confirm -}}
{{- fail (printf "ha.postgres: confirmWriterChange is %q, but the writer does not change (the live Service cirrus-postgres already selects %s); remove it" $confirm $live) -}}
{{- end -}}
{{- end -}}

{{/* S03-23 (#212 re-review): the same check with HA off, where postgres.yaml always runs cirrus-postgres
as the writer, and fail closed: while the live Service cirrus-postgres (.live, from lookup) selects any
other member, refuse, whatever ha.postgres.confirmWriterChange says. Values that dropped the ha block
after a failover would otherwise start the former writer on its stale data. The only way back to x1
is to promote cirrus-postgres back with HA on first (README "Rollback to x1"). With no live Service
(a fresh install, `helm template`) nothing is refused. Prints nothing. */}}
{{- define "cirrus.postgresWriterKept" -}}
{{- if .live -}}
{{- $live := get (dig "spec" "selector" (dict) .live) "app.kubernetes.io/name" | default "" -}}
{{- if not $live -}}
{{- fail "ha.postgres: the live Service cirrus-postgres selects no member by app.kubernetes.io/name, so the writer it routes to is unknown; check it by hand before any upgrade (README \"HA data tier\")" -}}
{{- else if ne $live "cirrus-postgres" -}}
{{- fail (printf "ha.postgres: the live Service cirrus-postgres selects %s as the writer, but HA is off, which starts cirrus-postgres as the writer on its own data. Keep the HA values (ha.enabled true, ha.postgres.writer %s). To return to x1, first promote cirrus-postgres back with HA on (README \"Rollback to x1\")" $live $live) -}}
{{- end -}}
{{- end -}}
{{- end -}}
