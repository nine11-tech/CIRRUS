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
