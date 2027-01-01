# S03-19 data tier values

This chart is a **configuration overlay**, not a deployable PostgreSQL or Kafka
cluster. It renders replication settings and PodDisruptionBudgets for the future
S03-21 application chart integration. No workload in the current `dev` baseline
has the selectors used here; applying the PDBs alone has no protective effect.
S03-23 must bind these values to actual StatefulSets, Secrets, PVCs, Services,
readiness probes and node scheduling on the designated host and verify failover.

`helm lint infrastructure/kubernetes/ha-data` and
`helm template cirrus-ha infrastructure/kubernetes/ha-data` validate rendering
when Helm is installed. The schema rejects fewer than three Kafka brokers or a
replication factor below two. The template rejects replication factor above the
broker count and minimum ISR above replication factor. PostgreSQL credentials
must arrive from a pre-existing Secret named by `postgresql.authRef`; this
chart creates none. The PostgreSQL primary is single writer, and the standby
setting refers to one or more replicas. Promotion is manual in this rehearsal.

The requested resources and persistence sizes are planning inputs, not claims
that PVCs or pods exist. PDB `minAvailable` is one for PostgreSQL and two for
Kafka. A PDB only controls voluntary evictions; it does not prevent loss from
power, disk or host failure. Scheduling across independent failure domains is
required before claiming host-level availability.

The Kafka `heapOpts` value (`-Xmx384m`) is a proposed workload input; this
configuration-only chart does not apply it to any broker. The 768 MiB limit and
512 MiB PostgreSQL limit match the separate rehearsal proposal, not measured
capacity on the designated host.

PostgreSQL minAvailable=1 does not protect the primary specifically: Kubernetes
may voluntarily evict it. Promotion is manual and writes may remain unavailable
until recovery. PDBs address certain voluntary evictions, not host failures;
configuration and PDBs alone do not demonstrate deployed workload HA.
The Kafka PDB counts selected pods, not the in-sync replicas for each partition;
even valid values do not guarantee that every partition retains its minimum ISR.

S03-23 (#60): the release chart's opt-in HA tier (`ha.enabled` in `charts/cirrus`) binds these
values to workloads: three brokers, two PostgreSQL members and their PDBs. `make k8s-render`
requires its replication factor and `min.insync.replicas` to equal this file's `kafka` values.
See [the chart README](../README.md#ha-data-tier-s03-23-opt-in). It is render- and unit-tested,
and its PostgreSQL scripts run against the pinned image (`make ha-postgres-live`); it ran once on a
disposable single-node k3s cluster (`docs/evidence/sprint-3/S03-23-ha-k3s-2026-12-29.md`), never on
the real host.
