# infrastructure/kubernetes

S03-11: the pinned CIRRUS release for the three-VM k3s cluster. One Helm chart,
[charts/cirrus](charts/cirrus), deploys the five services (auth, students, attendance,
notifications, recognition, plus the Recognition read API), the teacher UI (teacher-web),
PostgreSQL, Kafka and two release Jobs (Kafka topics, database migrations). Nothing here is deployed yet. The chart is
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
[replica-recovery/](replica-recovery/) holds the S04-02 synthetic sample workload for replica
recovery and scaling-bound checks (`make replica-recovery-check`), and the single-host limits.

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
| `charts/cirrus/templates/` | `services.yaml` (one Deployment, Service and ServiceAccount per service), `postgres.yaml`, `kafka.yaml`, `jobs.yaml` (topic, migration and database-role hooks), `reservations.yaml` (capacity held for planned workloads), shared rules in `_helpers.tpl` |
| `fixtures/values-fixture.yaml` | The values the render check uses: placeholder service images only |
| `charts/cirrus/templates/kafka-ha.yaml`, `postgres-ha.yaml` | The opt-in HA data tier (S03-23, #60), rendered only with `ha.enabled: true`; see [HA data tier](#ha-data-tier-s03-23-opt-in) |
| `fixtures/values-ha.yaml` | The HA overlay the render check applies on top of the fixture (JSON, valid YAML) |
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

**Release images come only from `ghcr.io/nine11-tech`.** Once pinned, each of the seven CIRRUS
images (`cirrus-auth`, `-students`, `-recognition`, `-attendance`, `-notifications`,
`-migrations`, `-teacher-web`) must be exactly
`ghcr.io/nine11-tech/cirrus-<name>[:<tag>]@sha256:<64 hex>`
([release_registry.py](../../scripts/checks/release_registry.py)). `make pins` checks it for
`target` (unless `tbd`) and for `current` when it is a reference, and `k8s_render.py --release`
checks it for every rendered container, so the release values check, which renders through
it, refuses a filled values file whose CIRRUS images are elsewhere. Another host, `localhost`,
no host, `docker.io`, another organization, upper case, a trailing `/` or a lookalike host
such as `ghcr.io.evil` is refused. Placeholders and third-party images keep their own rules.

*Local dry run only:* the publish dry run (`publish_service_images.py --local-registry
--registry localhost/nine11-tech`) pins to the loopback registry, and its `make pins` step
fails on those pins unless you opt in for that shell, with the exact registry:

```bash
export CIRRUS_LOCAL_RELEASE_REGISTRY=localhost/nine11-tech   # dry run only; unset afterwards
```

Only a loopback host (`localhost`, `127.0.0.1`, `[::1]`, optional port) is accepted; any other
value fails the check. `make pins` prints a `NOTE:` line while it is set. It is never set by
default, never in CI, and never for candidate X or Y: a dry run's pins are thrown away, not
committed. Without this check (before it lands), confirm by hand that every `cirrus-*` pin in
`infrastructure/versions.toml` and the filled values file starts with `ghcr.io/nine11-tech/`.

**Every container has requests and limits, sized to the VM budget.** The schema requires CPU
and memory for both. The check sums memory limits × replicas per pool and fails if the sum
exceeds the VM's RAM in
[single-host-plan.json](../architecture/single-host-plan.json) minus 1 GiB for Ubuntu and the
k3s agent. It also fails if the CPU requests exceed the VM's vCPUs. The general pool holds
the services, the read API, teacher-web, PostgreSQL, Kafka and the release Jobs (counted as
if they ran with everything else, although they exit after install), plus `reservations`:
512 MiB for an observability backend. It is in the plan but has no workload yet; a reservation
keeps its share out of the services' reach, and the check fails if a plan component on a
worker is neither rendered nor reserved. The reservation figure is a planning number, not a
measurement. With the defaults the general pool's memory limits come to 4,288 MiB of its
5,120 MiB (6 GiB minus the 1 GiB reserve) and its CPU requests to 1,000m of 2,000m. That
includes the migrations and database roles Jobs (128 MiB each), each pod sized with its
credential-file init container, teacher-web's 64 MiB limit, which replaced its 128 MiB
reservation, and the Attendance finalizer (S03-24: 25m / 64Mi requested, 128Mi limit).
Recognition is sized to the S03-13 ScaledObject's per-pod budget (requests equal limits,
1000m and 1536Mi), and the check counts it at the ScaledObject's `maxReplicaCount` (3), so
4.5 GiB of 8 GiB.

| Workload | Pool | Requests (CPU / memory) | Limits (CPU / memory) |
| --- | --- | --- | --- |
| auth | general | 50m / 96Mi | 500m / 256Mi |
| students | general | 50m / 128Mi | 500m / 256Mi |
| attendance | general | 100m / 128Mi | 500m / 384Mi |
| attendance-finalizer | general | 25m / 64Mi | 250m / 128Mi (one loop, one transaction per event) |
| notifications | general | 50m / 96Mi | 500m / 256Mi |
| teacher-web | general | 25m / 32Mi | 250m / 64Mi (nginx, one worker, static files) |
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

**Data stays on the claims.** PostgreSQL and Kafka keep their data on their
PersistentVolumeClaim, in a folder below the claim's root (a file system root holds
`lost+found`). An image `VOLUME` matters here: containerd mounts a container-scoped volume at
that path unless a pod volume is mounted exactly there. PostgreSQL's claim sits exactly on its
image `VOLUME` `/var/lib/postgresql`, and the data is in `18/docker` below it. Kafka's claim is
at `/var/lib/kafka` and its logs are in `/var/lib/kafka/kraft`, not in the image's `VOLUME`
`/var/lib/kafka/data`. The #58 rehearsal showed what goes wrong otherwise: with the logs in that
`VOLUME`, every broker restart started with no topics. The render check (`DATA_DIRS` in
`k8s_render.py`) fails if a data folder leaves its claim, sits at the claim's root, or falls under
a `VOLUME` of the pinned image. When an image digest changes, recheck that image's `VOLUME`s with
`crictl inspecti`.

**Secrets are referenced, never created.** The chart renders no `Secret`. Credentials reach
containers through `secretKeyRef` (never optional, never `envFrom`) or as files
(`credentialFiles`). A plain `env` entry whose name looks like a credential stops the render. The
Secrets are created out of band in the `cirrus` namespace, from files that never enter Git:

| Secret | Keys | Used by |
| --- | --- | --- |
| `cirrus-postgres` | `password` | PostgreSQL bootstrap superuser |
| `cirrus-students-db` | `dsn` | students' PostgreSQL DSN file, role `students_api` (`CIRRUS_STUDENTS_DSN_FILE`) |
| `cirrus-attendance-finalizer-db` | `dsn` | attendance-finalizer's PostgreSQL DSN file, role `attendance_finalizer` (`CIRRUS_ATTENDANCE_FINALIZER_DSN_FILE`); only that workload may mount it |
| `cirrus-notifications-db` | `dsn` | notifications' PostgreSQL DSN file, role `notifications_worker` (`CIRRUS_NOTIFICATIONS_DSN_FILE`) |
| `cirrus-attendance-db` | `dsn` | attendance's PostgreSQL DSN file, role `attendance_api` (`CIRRUS_DATABASE_DSN_FILE`); only that workload may mount it |
| `cirrus-attendance-keystone` | `credential.json` | attendance: the attendance-service user's application credential, for its Students roster and Recognition result bearers (`CIRRUS_KEYSTONE_SERVICE_CREDENTIAL_FILE`) |
| `cirrus-attendance-swift` | `credential.json` | Keystone application credential, uploader role (`CIRRUS_SWIFT_CREDENTIAL_FILE`) |
| `cirrus-recognition-swift` | `credential.json` | Keystone application credential, reader role (`CIRRUS_SWIFT_CREDENTIAL_FILE`) |
| `cirrus-recognition-writer-db` | `dsn` | the worker's PostgreSQL DSN file, role `recognition_worker` (`CIRRUS_RECOGNITION_DSN_FILE`) |
| `cirrus-recognition-reader-db` | `dsn` | the read API's PostgreSQL DSN file, role `recognition_api` (`CIRRUS_RECOGNITION_DSN_FILE`) |
| `cirrus-keystone-validation` | `credential.json` | auth, students, attendance and read API: the validation user's application credential, role `service` (`CIRRUS_KEYSTONE_VALIDATION_CREDENTIAL_FILE`) |
| `cirrus-module-scopes` | `module-scopes.json` | auth, students, attendance and read API: module to project and role (`CIRRUS_ATTENDANCE_MODULE_SCOPES_FILE`) |
| `cirrus-service-identities` | `service-identities.json` | students, attendance and read API (not auth): the calling services' Keystone user IDs and rights (`CIRRUS_KEYSTONE_SERVICE_IDENTITIES_FILE`) |
| `cirrus-recognition-keystone` | `credential.json` | read API: the recognition-service user's application credential, role `worker` (`CIRRUS_KEYSTONE_SERVICE_CREDENTIAL_FILE`) |
| `cirrus-kafka-tls` | `keystore.pem` | the Kafka broker's private key (unencrypted PKCS#8) followed by its certificate chain (`kafka.tls.keystoreRef`) |

The Swift CA bundle is not secret: it comes from the ConfigMap `cirrus-swift-ca` (key
`ca.pem`), mounted read-only (`configFiles`). The Kafka CA bundle comes the same way from the
ConfigMap `cirrus-kafka-ca` (key `ca.pem`, `kafka.tls.ca`), described below.

**Kafka takes TLS only.** These are the [S03-17 settings](../../scripts/tls/README.md) carried into
the chart, as groundwork for S03-22. The broker's one network listener, `cirrus-kafka:9092`,
is TLS 1.3 or 1.2. The KRaft controller listener is plaintext, but it is bound to the pod's
loopback, so the pod network cannot reach it. The listener is named `TLS`, not `SSL`, because
the image's start script wants a password-protected JKS keystore for any advertised `SSL://`
listener, and this broker uses a PEM keystore. The keystore is a credential file like the services' files: the
init container copies it, mode 0400, into the in-memory `/run/cirrus/secrets`. The broker trusts
the CA ConfigMap as its truststore.
Every client verifies the broker against the same ConfigMap and checks its host name:

- attendance, notifications and recognition get `CIRRUS_KAFKA_CA_FILE` (`configFiles`). Their Kafka
  clients merge `services/kafka_tls.py`'s settings: `security.protocol=ssl`, that CA,
  certificate verification and `https` host-name checking. The settings are added after the
  rest of the client config, so they cannot be overridden. With the variable unset (local
  Compose, tests) the clients stay plaintext. With it set to an unusable file they refuse to
  start;
- the topic Job passes `--command-config` with the same settings to every `kafka-topics.sh` run;
- the S03-13 ScaledObject reads the lag with `tls: enable` and the TriggerAuthentication
  `cirrus-recognition-kafka`, which gives KEDA that ConfigMap's `ca.pem` and nothing else.

The broker certificate must name `cirrus-kafka`, `cirrus-kafka.cirrus.svc.cluster.local` and
`cirrus-kafka-0.cirrus-kafka.cirrus.svc.cluster.local`, and be valid for `serverAuth`. The CA
private key never enters the cluster. [kafka-cert.sh](../../scripts/tls/kafka-cert.sh) (S03-22)
makes that CA and keystore outside the repo, and `make kafka-cert-check` runs the keystore on
the pinned broker with this chart's settings ([scripts/tls/README.md](../../scripts/tls/README.md#the-kafka-broker-certificate-kafka-certsh)):

```bash
sh scripts/tls/kafka-cert.sh ca "$CA_DIR"                # CA_DIR/ca.key stays with the operator
sh scripts/tls/kafka-cert.sh issue "$CA_DIR" "$OUT_DIR"  # OUT_DIR/keystore.pem, OUT_DIR/ca.pem
kubectl -n cirrus create secret generic cirrus-kafka-tls --from-file=keystore.pem="$OUT_DIR/keystore.pem"
kubectl -n cirrus create configmap cirrus-kafka-ca --from-file=ca.pem="$OUT_DIR/ca.pem"
kubectl apply -n cirrus -f infrastructure/kubernetes/autoscaling/recognition-kafka-triggerauthentication.yaml
```

For the release, [deploy_objects.py](../../scripts/kubernetes/deploy_objects.py) creates these
two objects with every other Secret and ConfigMap
([checkpoint 2 runbook](../../docs/operations/checkpoint2-deploy.md)).

The chart does not issue or rotate the certificate. A new keystore takes effect when the broker
restarts.

**Credential files are copied, not mounted.** The students, attendance, notifications and
recognition services read their DSN and Swift credential from files, and refuse a file that is
a symlink, has more than one link, is not owned by the service user or is not mode 0400/0600
(`services/startup.py` `private_line`, which Students and both Attendance factories use,
`services/notifications/notifications/__main__.py`, `infrastructure/swift/http_adapter.py`). A Secret volume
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

The password file must not end in a newline (write it with `printf '%s'`, not `echo`). The
postgres image sets the superuser password at `initdb` from a password file and drops the
newline, while the hook Jobs send `PGPASSWORD` with it. In the
[k3s rehearsal](../../docs/evidence/sprint-3/S03-21.md) this failed the migrations Job with
`password authentication failed for user "cirrus"`. Install into the namespace `cirrus`, as
these commands do: the recognition worker's `KAFKA_BOOTSTRAP_SERVERS` is the full name
`cirrus-kafka.cirrus.svc.cluster.local`, which KEDA needs.

**Settings follow the code.** The settings of every service but teacher-web are the names
their entry points read (`services/auth/__main__.py`, `services/students/__main__.py`,
`services/startup.py`, `services/attendance/runtime_factory.py` `attendance_config` and
`finalizer_config`, `services/notifications/notifications/__main__.py`,
`services/recognition/consumer.py` and `runtime.py`, `services/recognition/__main__.py`), plus,
for auth, students, attendance and the read API, the Keystone factory settings (`services/auth/keystone.py`,
`services/auth/service_token.py`; see "Keystone settings" below).
The render check requires each of them (`SERVICE_SETTINGS`), and `tests/test_k8s_render.py`
fails if an entry point starts reading a name the chart does not set. The worker runs with
`CIRRUS_RECOGNITION_PERSIST_RESULTS=1` (the check fails on any other value), so each terminal
result is stored before it is announced and the read API can serve it (the
[read-model decision](../../docs/decisions/0007-recognition-read-model.md)). That mode also
reads `CIRRUS_RECOGNITION_DSN_FILE`, a recognition-writer DSN.
Values with no safe default (project IDs, the Swift endpoint and container, retention,
the identity factories, the Keystone service project, the similarity threshold, and
`gateway.floatingIp`, from which the chart builds every gateway URL) are empty in
`values.yaml`, and an empty value stops the render, so each environment must set
them. The worker does not listen on a port, so it has no `port` and no Service.

**Auth and Students** (S03-24, settings listed on #61 and checked against the code on dev)
run their real entry points, `command: python3 -B -m services.auth` and
`python3 -B -m services.students` (`SERVICE_COMMANDS`), on port 8080 as `cirrus-auth` and
`cirrus-students`, the Services the S03-18 gateway routes `/api/v1/auth` and `/api/v1/students`
to. Both refuse to start without every setting ([Auth](../../services/auth/README.md),
[Students](../../services/students/README.md#start-the-service)):

- Auth: `CIRRUS_AUTH_BIND_HOST` and `CIRRUS_AUTH_PORT`, plus the four Keystone settings
  `services/startup.py` requires (validation credential, CA, service project, module scopes).
  `auth_validator` gives services no rights and reads no service map, so the chart gives
  Auth none, and the render check refuses one there. It also refuses `CIRRUS_AUTH_MODE` and
  `--synthetic`, which select the public demo identities;
- Students: `CIRRUS_STUDENTS_BIND_HOST`, `CIRRUS_STUDENTS_PORT`, `CIRRUS_STUDENTS_PROJECT_ID`
  (deployment input: the project the database belongs to, which a module of the scopes file
  must belong to), `CIRRUS_STUDENTS_DSN_FILE` (the `students_api` DSN from `cirrus-students-db`
  key `dsn`, a `credentialFiles` copy) and the five Keystone settings, the service map
  included: Attendance's service user needs `students.roster.read` in it to read a roster.
  Students takes its DSN only from that file and refuses any variable libpq reads
  (`services/libpq_env.py`); the render check refuses each of them on Students.

The bind hosts are `0.0.0.0`: the services accept an IPv4 address or a host name only, never
IPv6, and the render check applies the same rule (`bind_host_problem`, `bind_port_problem`),
which a test compares with `services/startup.py`. Both have a readiness probe on `GET /healthz`
with `timeoutSeconds: 7`, and the render check requires more than 5 s (`HEALTH_PROBES`):
Students' probe runs `SELECT 1` with the DSN's 5 s `connect_timeout`, and Auth's server gives
a slow client 5 s. Neither has a liveness probe: Students starts without its database and is
ready once it answers, Auth's probe does not ask Keystone, and an outage of either must not
restart the process. Their sizes (96–256 MiB and 128–256 MiB) are proposals, not measurements.

**Notifications** runs its two consumer groups with
`command: python3 -B -m services.notifications.notifications --from-environment` (the render
check requires that command, `SERVICE_COMMANDS`). That mode reads `KAFKA_BOOTSTRAP_SERVERS`,
`CIRRUS_KAFKA_CA_FILE` (required there: it refuses plaintext Kafka) and
`CIRRUS_NOTIFICATIONS_DSN_FILE`, the `notifications_worker` DSN as a `credentialFiles` copy. It
refuses a missing or unsafe setting, any variable libpq reads (`services/libpq_env.py`), a DSN
that leaves a field for libpq to fill in, any database login but `notifications_worker` with
exactly its rights, and a superuser or schema-owning database role
([services/notifications](../../services/notifications/README.md#deployed-start)). It serves no
HTTP API yet (S02-04), so it has no `port` and no Service; the gateway's
`/api/v1/notifications` route has no backend until that API lands.

**Attendance (`attendance` and `attendance-finalizer`, S03-24).** Two workloads of the one
Attendance image, each running a trusted factory of
[services/attendance/runtime_factory.py](../../services/attendance/runtime_factory.py) through
`runtime_main` (the render check requires both commands, `SERVICE_COMMANDS`):

```sh
python3 -B -m services.attendance --factory services.attendance.runtime_factory:attendance_config --mode http --bind 0.0.0.0 --port 8080
python3 -B -m services.attendance --factory services.attendance.runtime_factory:finalizer_config --mode outbox
```

- `attendance` is the HTTP API with its photo.stored dispatcher, as `cirrus-attendance` on
  port 8080, the Service the gateway routes `/api/v1/attendance` to by its port name `http`.
  The [Attendance README](../../services/attendance/README.md#s03-24-release-factory-r3r5-handoff)
  shows the same `--port 8080`, now also the default; the render check requires `--port` to
  equal the container's `http` port. Readiness is GET `/healthz` (SELECT 1, with
  the DSN's 5 s connect timeout), timeout 7 s, and there is no liveness probe: a database
  outage must not restart the process (`HEALTH_PROBES`). It reads `CIRRUS_DATABASE_DSN_FILE`
  (`attendance_api`), the Swift settings, the live Keystone validator's files, its own
  service credential `cirrus-attendance-keystone`, Kafka over TLS, and the two dependency URLs
  below. The factory selects `live_attendance_validator` itself, so the chart sets no
  `CIRRUS_ATTENDANCE_AUTH_FACTORY`, bind or port variable any more.
- `attendance-finalizer` publishes `attendance.generated` from the finalization outbox. One
  replica, no port, no Service. It gets exactly `CIRRUS_ATTENDANCE_FINALIZER_DSN_FILE`
  (`attendance_finalizer`, Secret `cirrus-attendance-finalizer-db`), `KAFKA_BOOTSTRAP_SERVERS`
  and `CIRRUS_KAFKA_CA_FILE`.
- **Least privilege between them** (the #202 review): the render check refuses any other
  setting, `envFrom` or volume on the finalizer (`EXACT_SETTINGS`), so no Keystone file, Swift
  setting, HTTP DSN or libpq variable can reach it. It refuses `CIRRUS_ATTENDANCE_FINALIZER_DSN_FILE`
  on the HTTP workload, and a role's DSN Secret mounted by any workload but that role's, under
  any setting name. Both workloads refuse every libpq variable (`PGHOST`, `PGPASSFILE`, …):
  the factories do too (`services/libpq_env.py`). The DSN files are whole DSNs naming host,
  dbname, user and password; the factories refuse any other login. The factories also refuse
  each other's credentials at start (#202): the HTTP one `CIRRUS_ATTENDANCE_FINALIZER_DSN_FILE`,
  the finalizer `CIRRUS_DATABASE_DSN_FILE`, `CIRRUS_SWIFT_CREDENTIAL_FILE` and any
  `CIRRUS_KEYSTONE_*_CREDENTIAL_FILE`, so the render check catches before install what the
  pods would refuse. Both stop on SIGTERM and flush Kafka for up to 10 s, inside the default
  30 s grace period (the chart sets no `terminationGracePeriodSeconds`).
- **Students and Recognition through the gateway** (#61, option A, agreed by @mizolah123,
  @khalidfaqir and @ChAoUiv04sh). `gateway.floatingIp` is the one deployment input, with no
  default; the chart builds `CIRRUS_STUDENTS_BASE_URL=https://<floating IP>/api/v1/students`
  and `CIRRUS_RECOGNITION_BASE_URL=https://<floating IP>/api/v1/recognition` from it
  (`gatewayEnv`; an IPv6 address goes in brackets), and the read API's
  `CIRRUS_ATTENDANCE_BASE_URL=https://<floating IP>/api/v1/attendance` the same way. The render fails if the address is
  missing or is not a literal IPv4 or IPv6 address (the template matches the form, the check
  parses it), if a URL is not HTTPS, carries a port, credentials, query or fragment, or has
  another path, or if any two gateway URLs in the release name different hosts. The gateway CA is IP-only (S03-17,
  #200), so a host name could not verify anyway. `CIRRUS_ATTENDANCE_DEPENDENCY_CA_FILE` comes
  from the ConfigMap `cirrus-gateway-ca`, key `ca.pem` (the file `scripts/tls/gateway-cert.sh`
  writes), the same ConfigMap the read API already uses; the check refuses any other ConfigMap
  or key (`GATEWAY_CA`). #200 creates no ConfigMap and names none: the deployer creates it
  from the gateway CA, `kubectl -n cirrus create configmap cirrus-gateway-ca --from-file=ca.pem=<gateway CA>`.
  **Option A still depends on @khalidfaqir's test that a pod can reach the floating IP** (k3s
  ServiceLB on `cirrus-general`, hairpin to its own address). Until that passes, these URLs
  are rendered and checked, not proven to connect.

**The Recognition read API (`recognition-api`)** is the worker's image with another entry
point (`command: python3 -B -m services.recognition`), listening on 8080 as
`cirrus-recognition-api`, the Service the S03-18 gateway routes `GET /api/v1/recognition/...`
to. Its readiness probe is `/healthz`, which checks the database. It reads session and photo
bindings from Attendance over verified HTTPS only, and Attendance serves plain HTTP inside the
cluster, so `CIRRUS_ATTENDANCE_BASE_URL` is the gateway's HTTPS address, built from
`gateway.floatingIp` like Attendance's own gateway URLs (it is no longer a separate input, so
the two cannot name different addresses), and the gateway CA comes from the `cirrus-gateway-ca`
ConfigMap. It runs on cirrus-general, not on the
recognition guest: S03-13's replica cap assumes that guest holds only worker pods
(`CHART_PLACEMENT` in the render check records this, because the plan names components, not
the read API). Its 96–256 MiB is a proposal, not a measurement.

**Keystone settings.** Attendance and the read API load a Keystone identity factory
(Attendance's factory calls `services.auth.keystone:live_attendance_validator` itself; the read
API takes `CIRRUS_RECOGNITION_AUTH_FACTORY`, for a real deployment
`services.auth.keystone:recognition_validator`; Auth and Students load theirs in code,
`auth_validator` and `students_validator`).
Every factory reads the same settings, so these four workloads get them, except the service
map on Auth ([Auth README](../../services/auth/README.md#keystone-integration) has the file
formats):

| Setting | From | Notes |
| --- | --- | --- |
| `CIRRUS_KEYSTONE_VALIDATION_CREDENTIAL_FILE` | `credentialFiles`, `cirrus-keystone-validation` | the one validation user, role `service` |
| `CIRRUS_KEYSTONE_CA_FILE` | `configFiles`, ConfigMap `cirrus-keystone-ca` (key `ca.crt`) | not secret; read by the TLS context, which follows the ConfigMap's symlink. The gateway's `keystone-transport` reads the same ConfigMap, and Traefik takes only its `tls.ca` or `ca.crt` key, so the chart uses `ca.crt` and the render check refuses any other key |
| `CIRRUS_KEYSTONE_SERVICE_PROJECT_ID` | `env`, deployment input | project of the validation credential |
| `CIRRUS_ATTENDANCE_MODULE_SCOPES_FILE` | `credentialFiles`, `cirrus-module-scopes` | required: the live factories stop without module scopes |
| `CIRRUS_KEYSTONE_SERVICE_IDENTITIES_FILE` | `credentialFiles`, `cirrus-service-identities` | without it no service identity has rights: Attendance would refuse the read API's calls. Required by Students; not given to Auth |
| `CIRRUS_KEYSTONE_SERVICE_CREDENTIAL_FILE` | `credentialFiles`, `cirrus-recognition-keystone` (read API), `cirrus-attendance-keystone` (attendance) | each service's own user: the read API's role `worker`; Attendance's for its roster and result reads |

The deployer creates the Keystone CA once per environment, as the
[gateway README](gateway/README.md) also says; the services and the gateway share it:

```bash
kubectl -n cirrus create configmap cirrus-keystone-ca --from-file=ca.crt=<DevStack CA bundle>
```

The read API gets its Attendance bearer from `CIRRUS_KEYSTONE_SERVICE_CREDENTIAL_FILE` and
renews it before expiry (`services/auth/service_token.py`). It refuses to start with that and
the test-only `CIRRUS_RECOGNITION_ATTENDANCE_TOKEN_FILE` together, so the chart no longer sets
the token file and the render check refuses it on the read API (`FORBIDDEN_SETTINGS`).
Attendance gets its Students and Recognition bearers the same way, from its own credential
(`cirrus-attendance-keystone`), never from the validation or Swift credential. The one service
map file serves all three workloads that read it, because each validator keeps only its own
permissions from an entry (`_service_identity`); so does Students, where Attendance's entry
needs `students.roster.read`. The worker (`recognition`) loads no Keystone factory and gets
none of these.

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

**Release Jobs.** `helm install` and `helm upgrade` run three hooks after the release
resources exist, in hook-weight order, and wait for each:

- `cirrus-kafka-topics` runs the pinned Kafka image's `kafka-topics.sh` for each topic in
  `kafkaTopics.topics`: create if missing, then fail if the partition count differs (an
  existing topic is never silently accepted). The render check requires the list, the
  replication factor and the topic config to equal
  [topics.json](../kafka/topics.json) with each topic's DLQ.
- `cirrus-migrations` runs `database/migrate.py apply --database cirrus` as the PostgreSQL
  bootstrap user. Its image is a release input with no default (`images.cirrus-migrations`):
  Python 3, the psql client and the repository's `database/` folder in `/opt/cirrus`, built
  from [docker/migrations](../docker/migrations/README.md).
- `cirrus-database-roles` (after the migrations) runs `database/roles.py apply` with the same
  image: one login role per [database/roles/](../../database/roles) file, holding exactly the
  grants in it (anything else on the application schemas is revoked, so a removed grant goes
  on the next upgrade). Every role membership the role holds, and every membership in it, is
  revoked too, so a login cannot `SET ROLE` to another role and no other role can act as it;
  the Job fails, changing nothing, if one cannot be revoked. Each role's password comes from the DSN Secret its service reads
  (`databaseRoles.logins`): the role is the DSN's user, and PostgreSQL receives only a
  SCRAM-SHA-256 verifier, never the password. Rotating a DSN Secret and running
  `helm upgrade` rotates the role. The render check requires the roles to equal the
  catalogue, each to read its service's Secret, and the Job to run after the migrations.
  Grants exist for the roles whose service code and least privilege are on dev:
  `attendance_api` (the Attendance HTTP service and its photo dispatcher: S02-19 uploads and
  the S03-01 sessions, review, drafts, finalization and CSV), `notifications_worker` (the
  Notifications consumers: [tests/test_postgresql_notifications.py](../../tests/test_postgresql_notifications.py)
  reruns their dispatch, delivery and runner tests as that role), `recognition_worker`,
  `recognition_api`, `students_api` (the Students HTTP service) and `attendance_finalizer` (the
  finalization dispatcher, `runtime_main --mode outbox`, the `attendance-finalizer` workload).
  [tests/test_postgresql_service_roles.py](../../tests/test_postgresql_service_roles.py) reruns
  the Students HTTP tests and the finalization outbox tests as those two. Students and
  attendance-finalizer read their DSNs from the same Secrets the Job sets `students_api` and
  `attendance_finalizer` from (`ROLE_LOGINS`); no role is left for the Job alone
  (`JOB_ONLY_LOGINS` is empty).
  [tests/test_postgresql_attendance_role.py](../../tests/test_postgresql_attendance_role.py)
  reruns Attendance's own PostgreSQL tests with the service connected as `attendance_api`;
  removing any one of its privileges makes them fail.

All three retry (`backoffLimit` 10, 15 minutes at most) while PostgreSQL or Kafka start, and
the services fail their own startup checks until they have run. Measured in Linux containers on
2026-12-23, outside a cluster: the topic script created the catalogue on a fresh pinned
broker as uid 1000 with a read-only root and a 384 MiB limit, a rerun passed unchanged, and a
topic with other partitions failed it; the migration command applied the seven migrations then
on dev (before #147's `attendance/003`) to
a fresh pinned PostgreSQL as uid 10001 with a 128 MiB limit, and a rerun applied nothing.
The image built from `docker/migrations` for linux/amd64 (native, on an Intel x86_64 host)
and linux/arm64 (QEMU emulation on the same host, not an arm64 CPU) then ran the migrations and the roles
the way the Jobs do (credentials copied into an in-memory folder at mode 0400, read-only
root, no capabilities, 128 MiB): both applied, reruns changed nothing, each role logged in
over TCP with SCRAM, and `recognition_api` was refused a `DELETE`.
[tests/test_postgresql_roles.py](../../tests/test_postgresql_roles.py) covers the roles
against an isolated cluster (exact grants, rotation, revocation, no password in the server
log, bad inputs); it runs with the other PostgreSQL tests.

**Release inputs (#61).** [deploy_objects.py](../../scripts/kubernetes/deploy_objects.py) checks
a private folder holding one file per key and creates every Secret and ConfigMap below; it
refuses a certificate that ends before the end of the run window (`--valid-until`), a DSN that
sets `hostaddr`, and an `--apply` without `--gateway-ip` (the floating IP the gateway pair must
verify for). It takes
the list from this chart's `values.yaml` and the gateway manifests (`--list`), and
`make deploy-objects-check` compares it with what the rendered chart mounts.
[values-release.example.yaml](values-release.example.yaml) lists every release value still to
fill in, and who gives it. `make release-values-check VALUES=<copy>` refuses a copy with any left
over, or with values the services refuse at start (a Swift project other than the Attendance
project or not 32 lowercase hex characters, a storage URL for another account, Recognition's
Swift values differing from Attendance's, a finalizer image other than attendance's, a Students
or Recognition API project other than Attendance's, a Keystone service project ID other than
the CIRRUS project, a service given another service's image). Once
versions.toml pins an image, `make release-values-pin` rewrites the template's placeholder for
it, so `make pins` still passes. The order for January 3 is in the
[checkpoint 2 runbook](../../docs/operations/checkpoint2-deploy.md).

**Install and removal order.** Create the Secrets and ConfigMaps the values reference first
(the chart creates none): `cirrus-postgres`, the per-service credential Secrets including
`cirrus-recognition-writer-db` and `cirrus-recognition-reader-db`, the four Keystone Secrets
above, the `cirrus-gateway-ca`, `cirrus-swift-ca` and `cirrus-keystone-ca` (key `ca.crt`)
ConfigMaps, and the filled `cirrus-recognition-models` claim. The read API no longer reads a
`cirrus-recognition-attendance-token` Secret; delete it once the new release runs. Each DSN
Secret names its role as the user (`attendance_api`, `attendance_finalizer`, `recognition_worker`,
`recognition_api`) with a 16-128 character URL-safe password; the roles Job creates the roles
from them. Then `helm install`; the hooks run after the Deployments are created.
Do not pass `--wait` or `--atomic` (which implies `--wait`): Helm would then wait for the
Deployments to become ready before it runs the post-install hooks, but the services stay
unready until the hook Jobs have created the topics, the schema and the roles, so the install
times out (and `--atomic` rolls it back). Give a longer `--timeout` instead, since Helm waits
for each hook Job in turn and each may retry for up to 15 minutes while PostgreSQL or Kafka
start, for example `helm install cirrus <chart> --namespace cirrus -f <values> --timeout 20m`;
the same applies to `helm upgrade`.
The Recognition read API's `CIRRUS_ATTENDANCE_BASE_URL` is `https://<gateway.floatingIp>/api/v1/attendance`,
built by the chart: the API refuses to start without that path, the gateway certificate is
IP-only, and the render check rejects a host name, another path, port or scheme, or a second
address.
`helm uninstall` removes the workloads but keeps the hook Jobs' last run and the PostgreSQL
and Kafka volumes; delete the Jobs, then the PVCs, only when the data is to go.

**One release per namespace, fixed names.** Resources are named `cirrus-<component>`, so
services can reach `cirrus-postgres:5432` and `cirrus-kafka:9092` without templated hostnames.

**Extension points.** Each service has an `autoscaling` section for S03-13 (KEDA) and an
`ingress` section for S03-18 (gateway). Setting either to `enabled: true` stops the render
until the chart renders them, so a value cannot silently do nothing. S03-13's ScaledObject is
in [autoscaling/](autoscaling/) as a standalone manifest; it targets the chart's
`cirrus-recognition` Deployment but is not rendered by the chart yet.

## HA data tier (S03-23, opt-in)

**Off by default; render-, unit- and container-tested, and run once on a disposable single-node
k3s cluster** (`docs/evidence/sprint-3/S03-23-ha-k3s-2026-12-29.md`). Nothing here has failed over on a real host: real-host acceptance is #60's window (January 4 or later, on
@khalidfaqir's host, with the #60 runbook that #206 prepares, `docs/operations/s03-23-ha-preparation.md`,
not on dev yet). With `ha.enabled: false` (the default, and the January 3 #61 x1 release)
`kafka-ha.yaml`, `postgres-ha.yaml` and the HA-only Job and mounts render nothing, and every other
manifest is byte for byte what the chart rendered before; `scripts/checks/ha_render_diff.py
--baseline <commit>` compares the fixture and release renders with a commit's, and `make k8s-render`
checks that `ha.*` changes nothing while off.

With `ha.enabled: true` (see `ha:` in `values.yaml`):

- **Kafka.** `cirrus-kafka` runs three KRaft brokers (broker and controller in one process), started
  together (`podManagementPolicy: Parallel`). Each broker's node ID is its pod index, it advertises
  its own pod name, and it keeps its log dir at `/var/lib/kafka/kraft` on its own claim
  (`kraft-cirrus-kafka-N`: never the x1 claim `data-cirrus-kafka-0`), never under the image's
  `VOLUME /var/lib/kafka/data` (#210). Every listener is TLS, the controller listener too, with the
  `kafka.tls` keystore: issue it with `CIRRUS_KAFKA_BROKERS=3 scripts/tls/kafka-cert.sh issue ...` so
  it names all three pods. A broker is ready only when it answers over verified TLS under its own
  name and `kafka-metadata-quorum.sh describe --status` shows an elected leader. The headless Service
  publishes brokers before they are ready, so the controllers find each other. A
  PodDisruptionBudget allows `maxUnavailable: 1` (two of three kept, the `ha-data` `kafkaMinAvailable`);
  pod anti-affinity is preferred, never required, because the general pool is one VM. The default
  replication factor, `min.insync.replicas` and the internal topics follow `ha-data` (3 and 2).
  Every Kafka client, the topic Job and the recognition worker (KEDA) bootstrap from all three pod
  names. The topic Job creates missing topics with RF=3 and `min.insync.replicas=2`. On a topic that
  already exists it first requires the partitions and the replication factor, and fails with the
  topic unchanged if either differs (an RF 1 topic is never given `min.insync.replicas=2`); only then
  does it alter `min.insync.replicas` and require the config. Reassigning partitions is not done by
  the Job.
- **PostgreSQL.** Two members, each its own StatefulSet and claim: `cirrus-postgres` (the x1
  StatefulSet, with x1's `serviceName`, selector and claim template) and `cirrus-postgres-standby`.
  The network takes TLS only (`pg_hba` has `hostssl` lines only), with the server key and
  certificate from `ha.postgres.tls` (a Secret, copied in memory); the standby, the release Jobs and
  every PostgreSQL client verify the writer (`sslmode=verify-full`) against the CA ConfigMap.
  Replication is asynchronous: a write the standby has not replayed is lost if the writer fails. A
  PodDisruptionBudget keeps one member; it does not protect the writer in particular.
- **The declared writer.** `ha.postgres.writer` names the writer. The Service `cirrus-postgres`,
  which every DSN Secret and the release Jobs name, selects that member only (by its StatefulSet's
  own label, so a recreated writer pod is selected again with nothing to relabel; with the x1 writer
  declared the selector is x1's). The declared writer is the only member that may initdb an empty
  claim; its `writer-guard` refuses to start on data that holds `standby.signal` (a standby nobody
  promoted); and it is ready only while out of recovery, so the Service never routes to a standby.
  The other member's `clone-standby` clones an empty claim from the writer and starts it as a
  standby, leaves a standby's data as it is, and refuses to start on data without `standby.signal`
  (a former writer's), so restarting or unfencing a member never makes a second writer; it is
  ready only while in recovery and streaming. Nothing in the chart promotes or fences: there is no
  automated failover.
- **The replication login.** The Job `cirrus-postgres-replication-login` (a post-install and
  post-upgrade hook, as the bootstrap user over verified TLS) provisions it on fresh data and on the
  existing x1 data, where initdb never runs again: `replication-login.sql` (ConfigMap
  `cirrus-postgres-ha`) creates `ha.postgres.replicationUser` if it is missing, refuses a superuser
  or a role with memberships, and sets exactly `LOGIN REPLICATION NOSUPERUSER NOCREATEDB NOCREATEROLE
  NOINHERIT NOBYPASSRLS` and a connection limit; psql's `\password` then sets the password from the
  Secret `ha.postgres.replicationPasswordRef`, sending only a SCRAM verifier computed in the Job.
  It runs at every upgrade, so rotating the Secret rotates the password. The standby's clone
  retries until it has run. **A running standby keeps the old password** (its passfile is written
  when its pod starts, and the Secret is not in the pod template): at its next reconnect the writer
  refuses it and it stops streaming. After the upgrade whose login Job set the new password, restart
  the standby: `kubectl -n cirrus rollout restart statefulset <the member that is not the writer>`
  (not a fenced member: it has no pod). `make ha-postgres-live` runs both the refusal and the restart.

### Install, fence and promote (manual)

**Install** (fresh, or from x1 below) is one `helm upgrade --install`, without `--wait` (see
"Release Jobs"). The declared writer is selected as soon as it is ready, the hooks run against it
(topics, migrations, roles, the replication login), and the standby's clone retries until the
login exists. There is no label to apply and no second phase.

**Fence and promote**, in this order; each step is checked before the next:

1. **Fence the writer:** `helm upgrade` with `ha.postgres.fenced: [<writer>]` (still declared the
   writer). It is rendered with 0 replicas and stays stopped across later upgrades. While the writer
   is fenced the PostgreSQL Jobs are not rendered (there is no writer to run them against), so the
   upgrade waits on nothing, and the Service `cirrus-postgres` has no endpoint: writes stop.
2. **Confirm the fence independently:** `kubectl -n cirrus get pod <writer>-0` reports NotFound and
   `kubectl -n cirrus get statefulset <writer> -o jsonpath='{.status.replicas}'` is 0. If its node is
   unreachable the old process may still run there: do not promote until that node is confirmed
   down. The chart cannot fence a partitioned host.
3. **Promote:** `kubectl -n cirrus exec <standby>-0 -c postgres -- psql -U <postgres.user> -d
   <postgres.database> -c 'SELECT pg_promote(wait => true)'`, then check `SELECT pg_is_in_recovery()`
   returns `f`.
4. **Declare it:** `helm upgrade` with `ha.postgres.writer: <promoted>`, `fenced: [<old writer>]` and
   `confirmWriterChange: "<old writer> to <promoted>"` (for example `"cirrus-postgres to
   cirrus-postgres-standby"`). The Service selects the promoted member; its pod restarts with the
   writer's template (its `writer-guard` refuses to start if step 3 was skipped); the Jobs run
   against it. Remove `confirmWriterChange` from the values right after: the next upgrade refuses it
   while the live Service already selects the declared writer, so it cannot confirm a later change.
5. **Rebuild the old member** (later, deliberately): its claim holds the former writer's data, so its
   `clone-standby` refuses to start on it. Review what it holds (writes the standby had not replayed
   are only there; backups are not covered here), then empty that claim by hand (irreversible: the
   chart never does it) and remove the member from `fenced`. It clones the writer as a standby.

**Warning: after a failover the old writer's data looks like a writer's.** Until it is rebuilt it
has no `standby.signal`, so the pods cannot tell it from the writer. Values that lose
`writer: <promoted>` would start it as the writer on its old data, missing every write made since
the failover, and refuse the promoted member. The chart default is `cirrus-postgres` with
`fenced: []`. `make ha-postgres-live` runs exactly this on the pinned image. Values that lose the
whole `ha:` block (for example an upgrade without `-f values-ha.yaml`) do the same: the chart
default is `ha.enabled: false`, and the x1 `cirrus-postgres` starts on the former writer's data.

So on a live cluster the HA render refuses a writer change without `confirmWriterChange`, and the
HA-off render refuses any: `postgres.yaml` always runs `cirrus-postgres` as the writer, so it fails
closed while the live Service selects another member, whatever `confirmWriterChange` says. To go
back to x1 after a failover, promote `cirrus-postgres` back with HA on first (see "Rollback to x1"
below). Both templates read the live Service `cirrus-postgres` (`lookup`) before Helm changes
anything, and the error names the writer that Service selects. A Service that selects no member by
name is refused too. This protects `helm upgrade` and `helm upgrade --dry-run=server` only:

- Keep every values file with the promoted writer.
- Until the rebuild, do not render offline and apply the result. `helm template`, `helm lint` and a
  client dry run have no live Service, so they refuse nothing.
- Do not `helm uninstall` and reinstall. The Service goes but the claims stay, so the reinstall has
  nothing to compare against.
- Do not `helm rollback` to a revision from before the declare. A rollback applies that revision's
  stored manifests without rendering, so its Service selects the old writer again.

### From the x1 release, and back

`python3 -B scripts/checks/k8s_render.py --ha` (`check_ha_transition`, also in `--self-test`)
compares the x1 and HA renders: a StatefulSet in both keeps its immutable fields (`serviceName`, selector, `volumeClaimTemplates`, `podManagementPolicy`),
except `cirrus-kafka`, which is replaced, on claims none of which is x1's. On a disposable k3s
cluster the guard refused the upgrade with the x1 broker present, changing nothing, and after the
runbook the API accepted the in-place `cirrus-postgres` patch (same object and claim) (`docs/evidence/sprint-3/S03-23-ha-k3s-2026-12-29.md`).

- **PostgreSQL: in place.** `helm upgrade` from x1 with `ha.enabled: true` patches `cirrus-postgres`
  (its template only), whose pod restarts on `data-cirrus-postgres-0` with the TLS-only settings;
  the x1 data has no replication login, so the Job creates it, and then the standby clones. Take a
  backup first: none is part of this chart.
  Before you add `sslmode=verify-full sslrootcert=/etc/cirrus/postgres-ca/ca.pem` to each DSN Secret
  (see "PostgreSQL clients" below), keep a copy of its x1 value for a rollback, outside the cluster
  and as a credential.
- **Kafka: replaced.** The x1 broker cannot become an HA broker: `podManagementPolicy` and
  `volumeClaimTemplates` are immutable, and its metadata log names node 1 on localhost as the only
  voter. With the release quiesced (no attendance being finalized, every consumer group at lag 0;
  an event not yet published stays in its outbox and goes to the new brokers):
  1. check that deleting the StatefulSet keeps its claim: `kubectl -n cirrus get statefulset
     cirrus-kafka -o jsonpath='{.spec.persistentVolumeClaimRetentionPolicy}'` must not show
     `whenDeleted: Delete` (the chart never sets it; the default keeps the claim);
  2. `kubectl -n cirrus delete statefulset cirrus-kafka`: the x1 broker stops and
     `data-cirrus-kafka-0` stays. Until then the HA render refuses (a `lookup` of the live
     StatefulSet), before Helm changes anything;
  3. reissue `cirrus-kafka-tls` with `CIRRUS_KAFKA_BROKERS=3`, create the HA objects below, then
     `helm upgrade`: the brokers start on new claims and the topic Job creates the topics at RF 3.
- **Rollback to x1**, only while `cirrus-postgres` is the declared writer. After a promotion the x1
  instance would start on the former writer's claim and miss every write since: promote back first.
  On a live cluster the HA-off render refuses the rollback while the live Service selects another
  member, even with `confirmWriterChange` set.
  Quiesce as above, check the HA `cirrus-kafka` StatefulSet's claim retention the same way, and
  delete it (the `kraft-cirrus-kafka-N` claims stay); otherwise `helm upgrade` fails on its immutable
  fields after it has changed other objects. Put back every DSN Secret's x1 value (the copy kept at the
  transition): a DSN with `sslmode=verify-full` fails against the x1 server, which has no TLS
  ("server does not support SSL"). Pods read their DSN only when they start, and the rollback
  upgrade restarts them. Then `helm upgrade` with `ha.enabled: false`:
  `cirrus-postgres` is patched back in place; Helm removes the standby's StatefulSet (its claim
  stays); the x1 broker returns on `data-cirrus-kafka-0` as it was at the transition, without the
  events produced to the HA brokers. The replication login stays until it is dropped by hand.

### What is checked, and what is not

- **Render:** `make k8s-render` (`--ha`, and `--self-test` with the HA cases that must pass and the
  bad copies that must fail) and `tests/test_k8s_render_ha.py`, a failure test per rule.
  The writer-change guard: `--ha` and `--self-test` copy the chart's own `_helpers.tpl` into
  `scripts/checks/k8s_writer_probe` and run `cirrus.postgresWriterChange` (HA on) and
  `cirrus.postgresWriterKept` (HA off) in the pinned helm image on `WRITER_CHANGE_CASES` (18 live
  Service, writer and confirmation cases that must pass or be refused), and check that
  `postgres-ha.yaml` and `postgres.yaml` call them with the live Service before any object.
- **Containers:** `make ha-postgres-live` (`scripts/checks/ha_postgres_live.py`) runs the rendered
  server arguments, `pg_hba`, init scripts, probes and the login Job's script and SQL on the pinned
  PostgreSQL image with a throwaway CA: x1 data kept and given the login (twice, then a rotated
  password), the standby's verified clone and TLS stream, plaintext and another CA refused, the
  Attendance finalizer's own connector logging in as its restricted role over `verify-full` with
  the members' CA (and refused with another CA), the writer-guard and the former-writer refusal,
  a password rotation with the standby running (refused at its reconnect, streaming again after a
  restart), the review case (default values after a failover: the old writer starts on stale data
  and the promoted member is refused, which the render then refuses), and a fresh install. It needs
  the image on disk and never pulls. It is not Kubernetes: no StatefulSet patch, Helm hook or
  Service routing is covered here.
- **k3s (once, by hand):** `docs/evidence/sprint-3/S03-23-ha-k3s-2026-12-29.md` records a disposable single-node k3s run: a fresh
  install, fence, promote, declare, the refused unfence and the rebuild, with every release Job
  completing and never two writers in the samples; and x1 to HA through the runbook. A second
  run checked the writer-change guard against a live API server (10 of 10). Rollback was not run.
- **Objects the HA tier adds** (`scripts/kubernetes/deploy_objects.py` creates the #61 release's
  objects and skips `ha:`, so these are the operator's for the rehearsal): the Secret
  `cirrus-postgres-replication` (key `password`, the replication login's), the Secret
  `cirrus-postgres-tls` (`tls.key`, `tls.crt`) and the ConfigMap `cirrus-postgres-ca` (`ca.pem`), plus
  `cirrus-kafka-tls` reissued with `CIRRUS_KAFKA_BROKERS=3`.
- **PostgreSQL clients.** In HA mode every workload with a database DSN (the finalizer included)
  mounts the members' CA at `/etc/cirrus/postgres-ca/ca.pem`; the check refuses a client without it,
  and refuses that mount on the finalizer with HA off. A client verifies the writer only if its DSN
  Secret (the operator's) adds `sslmode=verify-full sslrootcert=/etc/cirrus/postgres-ca/ca.pem`;
  the services refuse libpq variables, so the DSN is the only place for it. Only the finalizer's
  connector has been run that way (above).
- **Not covered here:** a PostgreSQL certificate script (the Secret and ConfigMap are the operator's,
  naming `cirrus-postgres` and `cirrus-postgres.<namespace>.svc.cluster.local`); backups and restore;
  measured memory, including the readiness probe's second JVM in each broker; storage on
  `local-path` (each claim is `kafka.storage` / `postgres.storage` size); the rollback to x1; and any multi-node or real-host run.
- **Known limits (rehearsal only).**
  - The Kafka controller listener (port 9093) is on the pod network, so the controllers find each
    other. It is TLS with the broker keystore, but there are no client certificates and no
    NetworkPolicy. Any pod that can reach it can talk to the controllers.
  - The topic Job's time is measured once per case, on a GitHub-hosted runner only (#212,
    [run](https://github.com/oubellaismail/CIRRUS/actions/runs/52997433988)): one pinned k3s node
    (AMD EPYC 9V74, 4 vCPU), the HA fixture with three TLS brokers, and the Job as rendered (CPU
    limit 500m). PostgreSQL and the other release Jobs were off. A fresh install took 286 s and an
    upgrade on existing topics 276 s, both on the first try, against
    `kafkaTopics.activeDeadlineSeconds: 900`. Each topic takes about 34 s: five sequential JVM runs
    under the CPU limit. On cores twice as slow it would be about 570 s, and a retry counts against
    the same deadline. The real host is not measured. The Dec 29 k3s install and declare hooks took
    644 s and 613 s in all, which fits about 280 s of topics plus the PostgreSQL Jobs.
  - The writer-change guard needs a live Service (above).
  - Idle use on the S03 host, with HA off (January 1, 2027, candidate Y, `kubectl top`, read-only,
    no upload or Job running; [#212](https://github.com/nine11-tech/CIRRUS/pull/212#issuecomment-8288132590)):
    the General node 1,237 MiB of about 5.9 GiB, one Kafka broker 564 MiB, one PostgreSQL member
    40 MiB, the seven application pods on General 243 MiB together. So three brokers and two
    PostgreSQL members would likely fit at idle with the applications up, about 2.5 GiB. This is
    not measured under load, so the #206 window below stays the rule on this host.
- **Budget.** `fixtures/values-ha.yaml` is the #206 window: the general-pool applications at 0
  replicas, the finalizer at its one. Data 3,328 MiB, Jobs 768 MiB and the 512 MiB reservation
  plus the finalizer's 128 MiB: 4,736 of the 5,120 MiB the check allows on cirrus-general. These
  are limits, not measurements; with the applications back the check refuses the render.

## What the render check proves

[k8s_render.py](../../scripts/checks/k8s_render.py) parses the rendered manifests without a
YAML library: the helper chart [k8s_yaml2json](../../scripts/checks/k8s_yaml2json) runs in the
same helm container and turns each manifest into JSON. The check covers:

- every container (init containers included) uses a listed, digest-pinned image;
- every container has CPU and memory requests and limits;
- the hardening listed above holds;
- no Secret is rendered and credentials come from `secretKeyRef` or the copied credential files;
- a Secret volume is mounted only by an init container;
- auth, students, attendance, attendance-finalizer, notifications, recognition and the read
  API get every setting their entry points and Keystone factories read; auth, students and
  notifications run their entry point (never Auth's `--synthetic` demo) and attendance and the
  finalizer their factory commands, the worker persists results, the read API's Attendance URL
  is `https://<gateway.floatingIp>/api/v1/attendance`, and the read API has no test-only
  Attendance token file; Auth gets no `CIRRUS_AUTH_MODE` and no service map, Students no libpq
  variable, and both bind to an IPv4 address or host name and a valid port;
- auth, students and attendance are ready on `GET /healthz` (port `http`) with a timeout above
  5 s, and have no liveness or startup probe;
- attendance listens on the port its Service targets; it reaches Students and Recognition, and
  the read API reaches Attendance, at `https://<one literal IP>/api/v1/...` (one IP across the
  release), and both verify the gateway against `cirrus-gateway-ca` key `ca.pem`;
- attendance-finalizer has exactly its three settings and their mounts, one replica and no
  port or Service; neither Attendance workload has a libpq variable, and no workload mounts
  another role's DSN Secret;
- every file the code reads as private (`PRIVATE_FILES`: the Keystone credentials, module
  scopes and service map, the DSNs and the Swift credentials) is a `credentialFiles` copy,
  never a ConfigMap;
- the worker's model folder is a read-only mount of a read-only PersistentVolumeClaim;
- every read of the `cirrus-keystone-ca` ConfigMap uses key `ca.crt`, the key the gateway reads
  too, and `CIRRUS_KEYSTONE_CA_FILE` comes from it;
- teacher-web is static files only: one container, no env, no init container, no Secret or
  ConfigMap volume, the image's user (10001:10001) and port (8080), a readiness probe on
  `/healthz` and a Service with a port named `http` for the gateway
  ([web_image.py](../../scripts/checks/web_image.py) defines what the image provides);
- the topic Job creates exactly the `topics.json` catalogue;
- Kafka is TLS only: every listener reachable from the pod network maps to `SSL`. A plaintext
  listener must be bound to loopback. The advertised and inter-broker listeners are `SSL`, TLS
  1.2 and 1.3 only, PEM stores, and `https` host-name checking. The keystore is a copied
  credential file and the truststore is a mounted ConfigMap key. Every workload with a Kafka
  bootstrap setting sets `CIRRUS_KAFKA_CA_FILE` from that same key. Every `kafka-topics.sh` run
  uses `--command-config` with `security.protocol=SSL`, host-name checking and that CA. The
  TriggerAuthentication names the same ConfigMap and key;
- the roles Job sets exactly the `database/roles/` roles, each from its service's DSN Secret,
  after the migrations, and each service reads its DSN only from its credential-file copy (not
  a ConfigMap, a `secretKeyRef` value or a plain path);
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

`--self-test`, which `make k8s-render` runs, renders 158 bad copies of the fixture, then runs the release values self-test (`release_values.py`). Examples
include an image without a digest, a missing limit, a credential in plain env, a service on
the wrong VM, an over-budget pool, a root user, autoscaling or ingress enabled too early, an
empty deployment input, a setting the service reads left out, an init container over the
VM budget, recognition sized apart from S03-13, a short Kafka name KEDA cannot resolve,
persistence off or without its DSN, the read API without its CA, with an Attendance URL
missing its path, by host name, on another address, path or port, over `http`, set twice or
left out, or on the recognition guest,
a topic left out or resized, changed retention, no migration image, a role left out, unknown
or read from another Secret, a service DSN moved without its role, the roles Job off, a
reservation over budget, Kafka without its TLS settings or keystore key, a Kafka client
without the CA or trusting another CA, the broker CA moved without KEDA's; teacher-web
left out, also reserved, without an image or limits, over budget, on the recognition guest,
with a setting, a Secret, a credential file or a ConfigMap, on another port, without a
readiness probe, or as another user; notifications without its `--from-environment` command,
its Kafka address or its DSN, with its DSN from a ConfigMap, a `secretEnv` value or a plain
path, without its role, or with its DSN moved but not its role; auth without its start
command, in its `--synthetic` demo or its fake identity mode, without its bind host or module
scopes, given the service map, with its validation credential from a ConfigMap, the Keystone
CA from key `ca.pem`, an IPv6 bind or a 5 s probe timeout; students without its start command
or project, without the service map or with it from a ConfigMap, without the Keystone CA or
with it from another ConfigMap, with its DSN from a ConfigMap, a `secretEnv` value or a plain
path, with its DSN moved but not its role, without `students_api`, with a libpq variable, an
IPv6 bind, the default 1 s probe timeout, no readiness probe or a liveness probe;  attendance in its legacy
mode, the outbox mode or with the finalizer factory, its `--port` apart from its Service
port, the floating IP left out, a host name, out of range, with a port or a malformed IPv6, a
dependency URL over `http`, by host name, on a second address, on another path or set twice,
the dependency CA from the Keystone CA or another key or left out, its service credential left
out or from a ConfigMap, the finalizer DSN or its Secret under another name, a libpq variable,
and its probe too short, missing or a liveness probe; the finalizer left out, without or with
another command, with the HTTP DSN, a Keystone credential or CA, the Swift or its own Keystone
credential (each also refused by name, as `finalizer_config` refuses them), a Swift setting, a Secret
value, a libpq variable or a model volume, two replicas, a port and Service, without the
Kafka CA, its DSN from a ConfigMap or moved without its role, holding the HTTP login, or on
the recognition guest;
`attendance_finalizer` read from another Secret; a Keystone
credential, module scopes or service map from a ConfigMap, a Keystone setting left out, the
Keystone CA from key `ca.pem` or from another ConfigMap, the test-only token file next to the
service credential, and a model cache that is missing or not a claim.
It passes only if each copy fails at the expected stage (helm or the check) for the expected
reason. [tests/test_k8s_render.py](../../tests/test_k8s_render.py) runs under `make ci` with no
Docker. It mutates manifests one rule at a time, for the rules values cannot reach (for
example privileged containers, hostPath, a rendered Secret, `envFrom`, a plaintext or
`0.0.0.0` controller listener, TLS 1.1, or one `kafka-topics.sh` run without TLS).

## Release and rollback (S04-01)

[scripts/release/release.py](../../scripts/release/release.py) releases one service as a Git
commit plus an image digest and writes the values overlay for this chart. `rollback` restores
the previous digest. `make release-rehearsal` rehearses both with a sample image and a stub
target. See the [runbook](../../docs/operations/release-rollback.md).

## Not yet

- The hook Jobs on k3s: the measurements above ran in plain containers, not a cluster.
- A pushed migrations image: `images.cirrus-migrations` is a placeholder until the release
  build, and the arm64 image has run only under emulation.
- A role for the S03-07 retention maintenance job (`services/retention.py`): the chart does
  not run it, and its grants (docs/operations/privacy-retention.md) need their own role.
- Auth and Students images: `images.cirrus-auth` and `images.cirrus-students` are
  placeholders, so the chart's commands and their `sh` and `cat` for the credential-file
  installer are checked against the code only, not against a built image.
- The Notifications HTTP API (S02-04) and a health probe: the consumers have no endpoint, so
  the pod has no readiness probe and the gateway route has no Service behind it.
- Attendance on a cluster. Both workloads render and pass the check, and both commands were
  started with the rendered environment against local fakes only (the S03-24 PR has the
  evidence). Not verified: a real Keystone, Students and Recognition behind the real gateway,
  the floating IP, a pod reaching it (@khalidfaqir's test on #61), and the built image.
  `make k8s-render` cannot prove a TLS connection; the factory and its tests do.
- Probes for the other services: only auth, students, attendance, the read API and
  teacher-web have a health endpoint in the chart (`probes` takes them).
- The recognition model claim on k3s: the fill Job is rehearsed in local containers with
  synthetic files only, not run on a cluster or against Hugging Face. The worker's startup
  check against `models.lock.json` is the verification.
- A real Keystone: the settings are rendered and checked, not used against Keystone yet;
  the validation user's policy change is in the Auth README and is not verified.
- The observability workload: the chart holds its reservation only.
- A published teacher-web image: `make web-image` builds and checks it locally
  ([infrastructure/docker/teacher-web](../docker/teacher-web/README.md)). The release build,
  `make web-image-release VITE_KEYSTONE_PROJECT_ID=<id>`, needs the deployment's Keystone
  project ID and fixes it in the image. Its digest is pinned with the other release images.
- NetworkPolicies, and PodDisruptionBudgets outside the opt-in HA tier.
- TLS for PostgreSQL in the x1 release and for the services' HTTP: only Kafka is done, and
  PostgreSQL only in the opt-in HA tier.
- KEDA reading the lag over TLS has not been run. The live check now uses a TLS broker,
  the TriggerAuthentication and the CA ConfigMap, but it needs the KEDA release download.
  The TriggerAuthentication is not validated against a schema, because only KEDA's ScaledObject
  schema is vendored.
- Rotating the Kafka certificate. `kafka-cert.sh` issues it by hand (S03-22); cert-manager, as
  `scripts/tls/README.md` describes, is not set up. The opt-in HA tier moves the controller
  listener to TLS and needs the keystore issued with `CIRRUS_KAFKA_BROKERS=3`.
- Validation of the chart against the Kubernetes API schemas. kubeconform is pinned in
  `versions.toml` (S03-13 uses it for the ScaledObject), but the chart check needs a pinned
  Kubernetes schema bundle, because it runs without network access.

### Single-instance PostgreSQL TLS (S03-22)

For a new candidate, provision a PostgreSQL server certificate with a DNS SAN
matching the host in the client DSNs (the chart Jobs use `cirrus-postgres`).
In the release namespace, create a TLS Secret containing `tls.crt` and `tls.key`,
and a ConfigMap with the issuing CA in `ca.crt`. Set
`postgres.tls.enabled=true`, `postgres.tls.serverSecret` and
`postgres.tls.caConfigMap` in the release override. Keep the private key and DSNs
outside Git. Only the init container mounts the two Secret fields. It copies
them as the PostgreSQL user into a memory-backed volume with mode 0400 per
file. The server mounts the copies read-only at `/run/cirrus/secrets`. Replace
the Secret and restart the StatefulSet when rotating the server key or certificate.

This switch requires `postgres.enabled=true`. The chart rejects combining it
with `ha.enabled=true`. The HA tier in #212 has its own TLS settings. Keep
the single-instance switch off for HA. Neither setting changes the running
checkpoint Y. Provision the additional TLS Secret and CA ConfigMap separately
from the default deployment kit before enabling the single-instance switch.

Before enabling the listener, configure every database service DSN Secret
with `host=cirrus-postgres sslmode=verify-full gssencmode=disable
sslrootcert=/etc/cirrus/postgres-ca/ca.crt`, preserving its dedicated database
role and password. The chart mounts this CA for services with a DSN credential
file. The migrations and role setup Jobs get the equivalent libpq settings
from the chart. The server admits TCP only through TLS and SCRAM, for both
IPv4 and IPv6. The filesystem Unix socket remains local to the server pod.
Coordinate enabling server and client settings in one maintenance window.
Check all six service DSNs privately. Helm only sees the references to them.

For an offline rehearsal, run `make k8s-render` to check the baseline and
the [TLS overlay](fixtures/values-postgres-tls.yaml), then
`python3 -B scripts/checks/postgres_tls_check.py` with Docker. The latter
runs the rendered installer and PostgreSQL entrypoint as the pod user on
empty tmpfs with synthetic credentials and no external network. It checks
file ownership, TLS negotiation, plaintext refusal and wrong-host and
wrong-CA failures. It cannot verify Kubernetes mounts or the real host.

From an authorized client with a scoped synthetic login, confirm a connection
using the CA and DNS name and query
`SELECT ssl, version FROM pg_stat_ssl WHERE pid = pg_backend_pid();`.
Then confirm the same endpoint rejects a connection with `sslmode=disable`
and `gssencmode=disable`, and that `verify-full` rejects an incorrect CA or
hostname. Check that both database Jobs and all database-backed services are
healthy. Record the deployed SHA, redacted results and timestamps on #59.
These checks cover PostgreSQL transport only. Record the gateway and Kafka
plaintext refusal and Swift at-rest round trip separately for #59.
