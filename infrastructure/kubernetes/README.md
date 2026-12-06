# infrastructure/kubernetes

S03-11: the pinned CIRRUS release for the three-VM k3s cluster. One Helm chart,
[charts/cirrus](charts/cirrus), deploys the five services (auth, students, attendance,
notifications, recognition), PostgreSQL and Kafka. Nothing here is deployed yet. The chart is
linted, rendered and checked in CI, and no cluster runs it.

```bash
make k8s-render                 # lint + template with the fixture, check, then prove bad copies fail
python3 scripts/checks/k8s_render.py --values <file> --release   # real values: placeholders rejected
```

`make k8s-render` needs Docker and nothing else: helm runs from the digest-pinned
`images.helm` in [versions.toml](../versions.toml), with no network and a read-only mount.

## Layout

| Path | What |
| --- | --- |
| `charts/cirrus/values.yaml` | Defaults: pools, resources, Secret references, PostgreSQL and Kafka images |
| `charts/cirrus/values.schema.json` | Shapes Helm enforces before rendering (digest pattern, requests and limits, Secret refs) |
| `charts/cirrus/templates/` | `services.yaml` (one Deployment, Service and ServiceAccount per service), `postgres.yaml`, `kafka.yaml`, shared rules in `_helpers.tpl` |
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
k3s agent. It also fails if the CPU requests exceed the VM's vCPUs. Today the general pool
holds 2.6 GiB of limits on 6 GiB, which leaves room for teacher-web and observability.
Recognition holds 2 GiB of 8 GiB, which leaves room for S03-13 to scale it out.

| Workload | Pool | Requests (CPU / memory) | Limits (CPU / memory) |
| --- | --- | --- | --- |
| auth | general | 50m / 96Mi | 500m / 256Mi |
| students | general | 50m / 128Mi | 500m / 256Mi |
| attendance | general | 100m / 128Mi | 500m / 384Mi |
| notifications | general | 50m / 96Mi | 500m / 256Mi |
| postgres | general | 100m / 256Mi | 1 / 512Mi (as in Compose) |
| kafka | general | 250m / 768Mi | 1 / 1Gi (as in Compose, heap 512m) |
| recognition | recognition | 1 / 1Gi | 2 / 2Gi |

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
recognition model cache. Kafka is the one reviewed exception: the `apache/kafka` start script
writes its generated configuration under `/opt/kafka`, so its root filesystem stays writable.
No pod mounts a Kubernetes API credential, because no workload calls the API server. Service
images must define a numeric non-root user. The chart runs them as 10001 (`serviceSecurity`).

**Secrets are referenced, never created.** The chart renders no `Secret`. Credentials reach
containers only through `secretKeyRef` (never optional, never `envFrom`). A plain `env` entry
whose name looks like a credential stops the render. The Secrets are created out of band in
the `cirrus` namespace, from files that never enter Git:

| Secret | Keys | Used by |
| --- | --- | --- |
| `cirrus-postgres` | `password` | PostgreSQL bootstrap superuser |
| `cirrus-students-db`, `cirrus-attendance-db`, `cirrus-notifications-db` | `password` | each service's database role |
| `cirrus-recognition-swift` | `id`, `credential` | Keystone application credential for the private Swift containers |

```bash
kubectl -n cirrus create secret generic cirrus-postgres --from-file=password=<file outside the repo>
```

The environment variable names (`CIRRUS_DB_*`, `CIRRUS_KAFKA_BOOTSTRAP`, `OS_APPLICATION_CREDENTIAL_*`)
are this chart's proposal. Each service owner confirms them when they build the image.

**One release per namespace, fixed names.** Resources are named `cirrus-<component>`, so
services can reach `cirrus-postgres:5432` and `cirrus-kafka:9092` without templated hostnames.

**Extension points.** Each service has an `autoscaling` section for S03-13 (KEDA) and an
`ingress` section for S03-18 (gateway). Until those templates land, setting either to
`enabled: true` stops the render, so a value cannot silently do nothing.

## What the render check proves

[k8s_render.py](../../scripts/checks/k8s_render.py) parses the rendered manifests without a
YAML library: the helper chart [k8s_yaml2json](../../scripts/checks/k8s_yaml2json) runs in the
same helm container and turns each manifest into JSON. The check covers:

- every container (init containers included) uses a listed, digest-pinned image;
- every container has CPU and memory requests and limits;
- the hardening listed above holds;
- no Secret is rendered and credentials come from `secretKeyRef`;
- tracked fixtures hold no Secret object;
- each workload runs on its planned pool, and each pool fits its VM.

`--self-test`, which `make k8s-render` runs, renders 13 bad copies of the fixture. Examples
include an image without a digest, a missing limit, a credential in plain env, a service on
the wrong VM, an over-budget pool, a root user, and autoscaling or ingress enabled too early.
It passes only if each copy fails at the expected stage (helm or the check) for the expected
reason. [tests/test_k8s_render.py](../../tests/test_k8s_render.py) runs under `make ci` with no
Docker. It mutates manifests one rule at a time, for the rules values cannot reach (for
example privileged containers, hostPath, a rendered Secret, `envFrom`).

## Release and rollback (S04-01)

[scripts/release/release.py](../../scripts/release/release.py) releases one service as a Git
commit plus an image digest and writes the values overlay for this chart. `rollback` restores
the previous digest. `make release-rehearsal` rehearses both with a sample image and a stub
target. See the [runbook](../../docs/operations/release-rollback.md).

## Not yet

- The topic catalogue job (S02-11 `topics.json` → `kafka-topics.sh`) and database role
  migrations as Jobs. Auto topic creation is off, so they are needed before a real deploy.
- Probes for the services: no health endpoint is in the contracts yet (`probes` takes them).
- NetworkPolicies, TLS on the Kafka listener and PodDisruptionBudgets.
- Validation against the Kubernetes API schemas (kubeconform). It needs a pinned schema
  bundle, because the check runs without network access.
