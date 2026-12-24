# infrastructure/kubernetes

S03-11: the pinned CIRRUS release for the three-VM k3s cluster. One Helm chart,
[charts/cirrus](charts/cirrus), deploys the five services (auth, students, attendance,
notifications, recognition, plus the Recognition read API), PostgreSQL, Kafka and two release
Jobs (Kafka topics, database migrations). Nothing here is deployed yet. The chart is
linted, rendered and checked in CI, and no cluster runs it.

```bash
make k8s-render                 # lint + template with the fixture, check, then prove bad copies fail
python3 scripts/checks/k8s_render.py --values <file> --release   # real values: placeholders rejected
```

`make k8s-render` needs Docker and nothing else: helm runs from the digest-pinned
`images.helm` in [versions.toml](../versions.toml), with no network and a read-only mount.

Related, outside the chart: S03-12's [guest bootstrap and fixture
validation](../../docs/operations/k3s-bootstrap.md) installs k3s on the guests; its offline
results do not claim an installed cluster. [autoscaling/](autoscaling/) holds the S03-13
recognition KEDA ScaledObject, checked offline by `make autoscaling-check`. The chart does not
include it yet (see "Extension points").

S03-19's [`ha-data`](ha-data/README.md) overlay versions PostgreSQL standby and Kafka
replication settings with PodDisruptionBudgets. It renders configuration and PDBs only; it
does not deploy StatefulSets or prove host-level availability, and this chart's render check
does not budget it. S03-23 must integrate the values with real workloads and verify recovery
on the designated host.

## Layout

| Path | What |
| --- | --- |
| `charts/cirrus/values.yaml` | Defaults: pools, resources, Secret references, PostgreSQL and Kafka images |
| `charts/cirrus/values.schema.json` | Shapes Helm enforces before rendering (digest pattern, requests and limits, Secret refs) |
| `charts/cirrus/templates/` | `services.yaml` (one Deployment, Service and ServiceAccount per service), `postgres.yaml`, `kafka.yaml`, `jobs.yaml` (topic and migration hooks), `reservations.yaml` (capacity held for planned workloads), shared rules in `_helpers.tpl` |
| `fixtures/values-fixture.yaml` | The values the render check uses: placeholder service images only |
| [scripts/checks/k8s_render.py](../../scripts/checks/k8s_render.py) | The render check, with [tests](../../tests/test_k8s_render.py) |

## Why it is built this way

**Images are one string, `name:tag@sha256:<digest>`.** It is the form `make pins` already
checks in Dockerfiles and Compose files. `make pins` now also reads every `values*.yaml` and
the YAML under this folder (chart templates excepted), so a chart image cannot bypass the
manifest. Helm checks the same pattern twice: once in the schema and once in the `cirrus.image`
helper. The render check then checks every rendered container against `versions.toml`.

**Service images are placeholders until they are built.** No service has a container image
yet. Each one is recorded in `versions.toml` as status `tbd` with a `placeholder`: tag
`0.0.0-placeholder` and an all-zero digest, which no registry serves. `make pins` accepts a
placeholder only under `fixtures/`, and `--release` rejects it. The chart has no default
service image, so a release must set every one. When a service image is built, its owner sets
`target` and `status` and drops `placeholder`.

**Every container has requests and limits, sized to the VM budget.** The schema requires CPU
and memory for both. The check sums memory limits × replicas per pool and fails if the sum
exceeds the VM's RAM in
[single-host-plan.json](../architecture/single-host-plan.json) minus 1 GiB for Ubuntu and the
k3s agent. It also fails if the CPU requests exceed the VM's vCPUs. The general pool holds
the services, the read API, PostgreSQL, Kafka and the release Jobs (counted as if they ran
with everything else, although they exit after install), plus `reservations`: 128 MiB for
teacher-web and 512 MiB for an observability backend. Those two are in the plan but have no
workload yet; a reservation keeps their share out of the services' reach, and the check fails
if a plan component on a worker is neither rendered nor reserved. The reservation figures
are planning numbers, not measurements.
Recognition is sized to the S03-13 ScaledObject's per-pod budget (requests equal limits,
1000m and 1536Mi), and the check counts it at the ScaledObject's `maxReplicaCount` (3), so
4.5 GiB of 8 GiB.

| Workload | Pool | Requests (CPU / memory) | Limits (CPU / memory) |
| --- | --- | --- | --- |
| auth | general | 50m / 96Mi | 500m / 256Mi |
| students | general | 50m / 128Mi | 500m / 256Mi |
| attendance | general | 100m / 128Mi | 500m / 384Mi |
| notifications | general | 50m / 96Mi | 500m / 256Mi |
| postgres | general | 100m / 256Mi | 1 / 512Mi (as in Compose) |
| kafka | general | 250m / 768Mi | 1 / 1Gi (as in Compose, heap 512m) |
| recognition | recognition | 1000m / 1536Mi | 1000m / 1536Mi (S03-13 budget) |

**Placement follows the deployment diagram.** `cirrus-general` runs the APIs, PostgreSQL and
Kafka. `cirrus-recognition` runs CPU inference. `cirrus-control` runs no application pod. Pods
select a pool with the node label `cirrus.nine11.tech/pool`. Heat names VMs `<prefix>-general`
and `<prefix>-recognition`, so the chart cannot select on the hostname. Each worker gets its
label when it joins k3s:

```bash
k3s agent ... --node-label cirrus.nine11.tech/pool=general        # on <prefix>-general
k3s agent ... --node-label cirrus.nine11.tech/pool=recognition    # on <prefix>-recognition
```

Recognition pods also tolerate an optional `cirrus.nine11.tech/pool=recognition:NoSchedule`
taint that keeps other pods off the inference VM. The check reads the placement from the
architecture plan, so a workload that moves pool, or that the plan does not place, fails.

**Pods run hardened.** Every pod runs non-root with seccomp `RuntimeDefault`. Every container
runs with no privilege escalation, all capabilities dropped and a read-only root filesystem.
Writable paths are explicit `emptyDir`s: `/tmp`, the PostgreSQL socket folder and the
in-memory credential copies described below. The recognition model folder is mounted
read-only. Kafka is the one reviewed exception: the `apache/kafka` start script
writes its generated configuration under `/opt/kafka`, so its root filesystem stays writable.
No pod mounts a Kubernetes API credential, because no workload calls the API server. Service
images must define a numeric non-root user. The chart runs them as 10001 (`serviceSecurity`).

**Secrets are referenced, never created.** The chart renders no `Secret`. Credentials reach
containers through `secretKeyRef` (never optional, never `envFrom`) or as files
(`credentialFiles`). A plain `env` entry whose name looks like a credential stops the render. The
Secrets are created out of band in the `cirrus` namespace, from files that never enter Git:

| Secret | Keys | Used by |
| --- | --- | --- |
| `cirrus-postgres` | `password` | PostgreSQL bootstrap superuser |
| `cirrus-students-db`, `cirrus-notifications-db` | `password` | each service's database role (`secretEnv`) |
| `cirrus-attendance-db` | `dsn` | attendance's PostgreSQL DSN file (`CIRRUS_DATABASE_DSN_FILE`) |
| `cirrus-attendance-swift` | `credential.json` | Keystone application credential, uploader role (`CIRRUS_SWIFT_CREDENTIAL_FILE`) |
| `cirrus-recognition-swift` | `credential.json` | Keystone application credential, reader role (`CIRRUS_SWIFT_CREDENTIAL_FILE`) |
| `cirrus-keystone-validation` | `credential.json` | attendance and read API: the validation user's application credential, role `service` (`CIRRUS_KEYSTONE_VALIDATION_CREDENTIAL_FILE`) |
| `cirrus-module-scopes` | `module-scopes.json` | attendance and read API: module to project and role (`CIRRUS_ATTENDANCE_MODULE_SCOPES_FILE`) |
| `cirrus-service-identities` | `service-identities.json` | attendance and read API: the calling services' Keystone user IDs and rights (`CIRRUS_KEYSTONE_SERVICE_IDENTITIES_FILE`) |
| `cirrus-recognition-keystone` | `credential.json` | read API: the recognition-service user's application credential, role `worker` (`CIRRUS_KEYSTONE_SERVICE_CREDENTIAL_FILE`) |

The Swift CA bundle is not secret: it comes from the ConfigMap `cirrus-swift-ca` (key
`ca.pem`), mounted read-only (`configFiles`).

**Credential files are copied, not mounted.** The attendance and recognition services read
their DSN and Swift credential from files, and refuse a file that is a symlink, has more than
one link, is not owned by the service user or is not mode 0400/0600
(`services/attendance/__main__.py`, `infrastructure/swift/http_adapter.py`). A Secret volume
fails all of these: the kubelet serves each key as a root-owned symlink into `..data`. So the
Secret volume is mounted only in an init container, `install-secret-files`, which runs as the
service user and copies each key with `umask 0377` into an in-memory `emptyDir` at
`/run/cirrus/secrets`. The service mounts that folder read-only, and `ENV_NAME` holds the path.
The init container uses the service image, so the image must provide `sh` and `cat`. The
render check refuses a Secret volume mounted in a service container, and a credential path that
is not on the read-only, in-memory folder. The Keystone validator reads its credential, module
scopes and service map the same strict way (`services/auth/keystone.py`, which also refuses a
symlink in any folder of the path), and so does the read API's service credential. Every
such file is listed in `PRIVATE_FILES` in the render check, which refuses it from a ConfigMap,
a `configMapKeyRef` or any path outside the copies, even where its name does not look like a
credential (the scopes and service map files).

```bash
kubectl -n cirrus create secret generic cirrus-postgres --from-file=password=<file outside the repo>
```

**Settings follow the code.** The attendance, recognition and read API settings are the
names their entry points read (`services/attendance/__main__.py`,
`services/recognition/consumer.py` and `runtime.py`, `services/recognition/__main__.py`), plus,
for attendance and the read API, the Keystone factory settings (`services/auth/keystone.py`,
`services/auth/service_token.py`; see "Keystone settings" below).
The render check requires each of them (`SERVICE_SETTINGS`), and `tests/test_k8s_render.py`
fails if an entry point starts reading a name the chart does not set. The worker runs with
`CIRRUS_RECOGNITION_PERSIST_RESULTS=1` (the check fails on any other value), so each terminal
result is stored before it is announced and the read API can serve it (the
[read-model decision](../../docs/decisions/0007-recognition-read-model.md)). That mode also
reads `CIRRUS_RECOGNITION_DSN_FILE`, a recognition-writer DSN.
Values with no safe default (project IDs, the Swift endpoint and container, retention,
the identity factories, the Keystone service project, the similarity threshold, the Attendance URL the read API calls) are
empty in `values.yaml`, and an empty value stops the render, so each environment must set
them. The worker does not listen on a port, so it has no `port` and no Service.

**The Recognition read API (`recognition-api`)** is the worker's image with another entry
point (`command: python3 -B -m services.recognition`), listening on 8080 as
`cirrus-recognition-api`, the Service the S03-18 gateway routes `GET /api/v1/recognition/...`
to. Its readiness probe is `/healthz`, which checks the database. It reads session and photo
bindings from Attendance over verified HTTPS only, and Attendance serves plain HTTP inside the
cluster, so `CIRRUS_ATTENDANCE_BASE_URL` is the gateway's HTTPS address and the gateway CA
comes from the `cirrus-gateway-ca` ConfigMap. It runs on cirrus-general, not on the
recognition guest: S03-13's replica cap assumes that guest holds only worker pods
(`CHART_PLACEMENT` in the render check records this, because the plan names components, not
the read API). Its 96–256 MiB is a proposal, not a measurement.

**Keystone settings.** Attendance and the read API load a Keystone identity factory
(`CIRRUS_ATTENDANCE_AUTH_FACTORY`, `CIRRUS_RECOGNITION_AUTH_FACTORY`; for a real deployment
`services.auth.keystone:live_attendance_validator` and `services.auth.keystone:recognition_validator`).
Every factory reads the same settings, so both workloads get all of them
([Auth README](../../services/auth/README.md#keystone-integration) has the file formats):

| Setting | From | Notes |
| --- | --- | --- |
| `CIRRUS_KEYSTONE_VALIDATION_CREDENTIAL_FILE` | `credentialFiles`, `cirrus-keystone-validation` | the one validation user, role `service` |
| `CIRRUS_KEYSTONE_CA_FILE` | `configFiles`, ConfigMap `cirrus-keystone-ca` (key `ca.pem`) | not secret; read by the TLS context, which follows the ConfigMap's symlink |
| `CIRRUS_KEYSTONE_SERVICE_PROJECT_ID` | `env`, deployment input | project of the validation credential |
| `CIRRUS_ATTENDANCE_MODULE_SCOPES_FILE` | `credentialFiles`, `cirrus-module-scopes` | required: the live factories stop without module scopes |
| `CIRRUS_KEYSTONE_SERVICE_IDENTITIES_FILE` | `credentialFiles`, `cirrus-service-identities` | without it no service identity has rights: Attendance would refuse the read API's calls |
| `CIRRUS_KEYSTONE_SERVICE_CREDENTIAL_FILE` | `credentialFiles`, `cirrus-recognition-keystone` | read API only: the recognition-service user, role `worker` |

The read API gets its Attendance bearer from `CIRRUS_KEYSTONE_SERVICE_CREDENTIAL_FILE` and
renews it before expiry (`services/auth/service_token.py`). It refuses to start with that and
the test-only `CIRRUS_RECOGNITION_ATTENDANCE_TOKEN_FILE` together, so the chart no longer sets
the token file and the render check refuses it on the read API (`FORBIDDEN_SETTINGS`).
Attendance reads no service credential yet: it makes no call to another service with one, so
the chart gives it none until its code does. The one service map file serves both workloads,
because each validator keeps only its own permissions from an entry (`_service_identity`). The worker (`recognition`) loads
no Keystone factory and gets none of these. Students and Auth have Keystone factories
(`students_validator`, `auth_validator`), but no entry point on this branch loads them, so the
chart wires nothing for them yet (see "Not yet").

**The recognition model.** The worker loads the selected detector and recognizer of
[models.lock.json](../../services/recognition/experiments/models.lock.json) from the folder
in `CIRRUS_RECOGNITION_MODEL_CACHE` (`services/recognition/runtime.py`, `baseline.py`). At
startup it checks the SHA-256 and size of the four files it needs against that lock, which is
part of the image, and stops on any difference; it never downloads at runtime. Today these are
`face_detection_yunet_2023mar.onnx`, `face_recognition_sface_2021dec.onnx`,
`yunet-fp32.LICENSE` and `sface-fp32.LICENSE` (about 39 MB). The chart mounts them read-only
from an existing PersistentVolumeClaim, `modelCache.claimName` (default
`cirrus-recognition-models`), in every worker replica, and the render check refuses an empty,
writable or missing model volume. No model weights are in Git, the chart or its values.
Fill the claim once per model pin, from the same image the worker runs, so the lock that
fills it is the lock that checks it (**rehearsed in local Linux containers, not yet run on a
cluster**; see below):

```bash
kubectl -n cirrus apply -f - <<'EOF'
apiVersion: v1
kind: PersistentVolumeClaim
metadata: {name: cirrus-recognition-models}
spec:
  accessModes: [ReadWriteOnce]   # local-path: one node, the recognition guest
  storageClassName: local-path
  resources: {requests: {storage: 256Mi}}
---
apiVersion: batch/v1
kind: Job
metadata: {name: cirrus-recognition-models-fill}
spec:
  backoffLimit: 2
  template:
    # The same hardening as the chart's pods, and no Kubernetes API credential.
    spec: {restartPolicy: Never, automountServiceAccountToken: false,
           nodeSelector: {cirrus.nine11.tech/pool: recognition},
           tolerations: [{key: cirrus.nine11.tech/pool, operator: Equal, value: recognition, effect: NoSchedule}],
           securityContext: {runAsNonRoot: true, runAsUser: 10001, runAsGroup: 10001, fsGroup: 10001,
                             seccompProfile: {type: RuntimeDefault}},
           volumes: [{name: models, persistentVolumeClaim: {claimName: cirrus-recognition-models}}],
           containers: [{
             name: fill,
             image: "<services.recognition.image of the release>",
             command: ["python3", "-B", "-c", "import sys; sys.path.insert(0, 'services/recognition/experiments'); import feasibility; feasibility.artifacts(download=True, cache='/models')"],
             securityContext: {allowPrivilegeEscalation: false, readOnlyRootFilesystem: true, capabilities: {drop: [ALL]}},
             resources: {requests: {cpu: 100m, memory: 64Mi}, limits: {cpu: 500m, memory: 128Mi}},
             volumeMounts: [{name: models, mountPath: /models}]}]}
EOF
kubectl -n cirrus wait --for=condition=complete job/cirrus-recognition-models-fill --timeout=10m
kubectl -n cirrus delete job cirrus-recognition-models-fill
```

`feasibility.artifacts(download=True)` fetches each file from its pinned Hugging Face commit,
checks size and SHA-256 before keeping it and keeps nothing that fails; on a rerun it only
verifies. The Job needs egress to `huggingface.co` once; the worker needs none. It runs from
the image's working directory, which must hold the repository's `services/` folder (the
read API's `python3 -B -m services.recognition` assumes the same). When the lock changes, fill a
new claim and point `modelCache.claimName` at it, so running workers keep a matching folder.
`ReadWriteOnce` on `local-path` serves every replica, because the worker pool is one node.

**Rehearsal of the fill Job, local containers only.** On 2026-12-24, in Docker on Linux, with
no network and no model weights:

```bash
python3 -B scripts/checks/model_fill_rehearsal.py --image cirrus-rehearsal/cirrus-recognition:rh2
```

[model_fill_rehearsal.py](../../scripts/checks/model_fill_rehearsal.py) reads the Job above
from this README and runs its exact command as its user and group (10001), with the volume's
group set as fsGroup 10001 would set it, a read-only root, no writable `/tmp`, a 128 MiB limit
(memory and swap) and the claim at `/models`. The image was a local rehearsal build of the
recognition image (repository in `/app`, user 10001), because no release image exists yet;
this branch's `feasibility.py` was mounted over the image's. The upstream files were random
bytes with the pinned sizes (about 39 MB), listed in a synthetic copy of `models.lock.json`
and served for the exact pinned Hugging Face URLs by a test shim. All eight checks passed:
the Job filled the claim with the four files at their pinned size and SHA-256, owned by 10001;
a rerun with every download refused passed by verifying only; a corrupt download failed the
Job and left no file or partial file; and a container with the claim mounted read-only at
`/var/cache/cirrus-models` verified all four files the way the worker does at startup, then
could not write there. A copy whose command writes to `/tmp` fails it.

It does not prove the real download from Hugging Face, the release image, k3s, the kubelet's
fsGroup handling or the `local-path` provisioner, and the worker's models were not loaded
(synthetic files are not models). `tests/test_model_fill_rehearsal.py` checks, without Docker,
that the Job this rehearsal reads still uses the chart's user, a read-only root and 128 MiB,
and downloads into the folder it mounts.

**Release Jobs.** `helm install` and `helm upgrade` run two hooks after the release resources
exist, and wait for them:

- `cirrus-kafka-topics` runs the pinned Kafka image's `kafka-topics.sh` for each topic in
  `kafkaTopics.topics`: create if missing, then fail if the partition count differs (an
  existing topic is never silently accepted). The render check requires the list, the
  replication factor and the topic config to equal
  [topics.json](../kafka/topics.json) with each topic's DLQ.
- `cirrus-migrations` runs `database/migrate.py apply --database cirrus` as the PostgreSQL
  bootstrap user. Its image is a release input with no default (`images.cirrus-migrations`):
  Python 3, the psql client and the repository's `database/` folder in `/opt/cirrus`.

Both retry (`backoffLimit` 10, 15 minutes at most) while PostgreSQL or Kafka start, and the
services fail their own startup checks until both have run. Measured in Linux containers on
2026-12-23, outside a cluster: the topic script created the catalogue on a fresh pinned
broker as uid 1000 with a read-only root and a 384 MiB limit, a rerun passed unchanged, and a
topic with other partitions failed it; the migration command applied the seven migrations to
a fresh pinned PostgreSQL as uid 10001 with a 128 MiB limit, and a rerun applied nothing.

**Install and removal order.** Create the Secrets and ConfigMaps the values reference first
(the chart creates none): `cirrus-postgres`, the per-service credential Secrets including
`cirrus-recognition-writer-db` and `cirrus-recognition-reader-db`, the four Keystone Secrets
above, the `cirrus-gateway-ca`, `cirrus-swift-ca` and `cirrus-keystone-ca` ConfigMaps, and the
filled `cirrus-recognition-models` claim. The read API no longer reads a
`cirrus-recognition-attendance-token` Secret; delete it once the new release runs. The database
roles behind the DSNs are an operator step today (the migrations create schemas and tables,
not login roles). Then `helm install`; the hooks run after the Deployments are created.
`helm uninstall` removes the workloads but keeps the hook Jobs' last run and the PostgreSQL
and Kafka volumes; delete the Jobs, then the PVCs, only when the data is to go. The auth, students and notifications settings
(`CIRRUS_LISTEN_PORT`, `CIRRUS_DB_*`, `CIRRUS_KAFKA_BOOTSTRAP`) remain this chart's proposal:
their entry points on dev read no settings yet. Each service owner confirms them when they
build the image.

**One release per namespace, fixed names.** Resources are named `cirrus-<component>`, so
services can reach `cirrus-postgres:5432` and `cirrus-kafka:9092` without templated hostnames.

**Extension points.** Each service has an `autoscaling` section for S03-13 (KEDA) and an
`ingress` section for S03-18 (gateway). Setting either to `enabled: true` stops the render
until the chart renders them, so a value cannot silently do nothing. S03-13's ScaledObject is
in [autoscaling/](autoscaling/) as a standalone manifest; it targets the chart's
`cirrus-recognition` Deployment but is not rendered by the chart yet.

## What the render check proves

[k8s_render.py](../../scripts/checks/k8s_render.py) parses the rendered manifests without a
YAML library: the helper chart [k8s_yaml2json](../../scripts/checks/k8s_yaml2json) runs in the
same helm container and turns each manifest into JSON. The check covers:

- every container (init containers included) uses a listed, digest-pinned image;
- every container has CPU and memory requests and limits;
- the hardening listed above holds;
- no Secret is rendered and credentials come from `secretKeyRef` or the copied credential files;
- a Secret volume is mounted only by an init container;
- attendance, recognition and the read API get every setting their entry points and Keystone
  factories read, the worker persists results, and the read API has no test-only Attendance
  token file;
- every file the code reads as private (`PRIVATE_FILES`: the Keystone credentials, module
  scopes and service map, the DSNs and the Swift credentials) is a `credentialFiles` copy,
  never a ConfigMap;
- the worker's model folder is a read-only mount of a read-only PersistentVolumeClaim;
- the topic Job creates exactly the `topics.json` catalogue;
- the S03-13 ScaledObject's target is rendered with requests and limits equal to its per-pod
  budget, and the Kafka address it reads (`bootstrapServersFromEnv`) is a fully qualified
  `<service>.cirrus.svc.cluster.local:<port>` of a rendered Service, because the KEDA operator
  resolves it from its own namespace;
- tracked fixtures hold no Secret object;
- each workload runs on its planned pool, and each pool fits its VM. A pod counts as the
  scheduler sizes it: the larger of its biggest init container and the sum of its running
  containers (sidecar init containers included), plus any pod overhead. The ScaledObject's
  target counts at its `maxReplicaCount`. Reservations count on their pool, and every plan
  component on a worker is rendered or reserved.

`--self-test`, which `make k8s-render` runs, renders 44 bad copies of the fixture. Examples
include an image without a digest, a missing limit, a credential in plain env, a service on
the wrong VM, an over-budget pool, a root user, autoscaling or ingress enabled too early, an
empty deployment input, a setting the service reads left out, an init container over the
VM budget, recognition sized apart from S03-13, a short Kafka name KEDA cannot resolve,
persistence off or without its DSN, the read API without its CA or on the recognition guest,
a topic left out or resized, changed retention, no migration image, a reservation dropped
or over budget, a Keystone credential, module scopes or service map from a ConfigMap, a
Keystone setting left out, the test-only token file next to the service credential, and a
model cache that is missing or not a claim.
It passes only if each copy fails at the expected stage (helm or the check) for the expected
reason. [tests/test_k8s_render.py](../../tests/test_k8s_render.py) runs under `make ci` with no
Docker. It mutates manifests one rule at a time, for the rules values cannot reach (for
example privileged containers, hostPath, a rendered Secret, `envFrom`).

## Not yet

- The hook Jobs on k3s: the measurements above ran in plain containers, not a cluster.
- Database login roles and their grants as a Job: the DSN Secrets assume they exist.
- Probes for the other services: only the read API has a health endpoint (`probes` takes them).
- The recognition model claim on k3s: the fill Job is rehearsed in local containers with
  synthetic files only, not run on a cluster or against Hugging Face. The worker's startup
  check against `models.lock.json` is the verification.
- Keystone for Students and Auth: their factories exist (`students_validator`,
  `auth_validator`), but no entry point loads one yet, so the chart sets no Keystone setting
  for them. Attendance's own service credential (`CIRRUS_KEYSTONE_SERVICE_CREDENTIAL_FILE`)
  waits until Attendance calls another service with it.
- A real Keystone: the settings are rendered and checked, not used against Keystone yet;
  the validation user's policy change is in the Auth README and is not verified.
- The teacher-web and observability workloads: the chart holds their reservations only.
- NetworkPolicies, TLS on the Kafka listener and PodDisruptionBudgets.
- Validation of the chart against the Kubernetes API schemas. kubeconform is pinned in
  `versions.toml` (S03-13 uses it for the ScaledObject), but the chart check needs a pinned
  Kubernetes schema bundle, because it runs without network access.
