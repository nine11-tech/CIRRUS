# infrastructure/kubernetes
SCAFFOLDED — Application workloads; manifests pending target cluster selection.
No runnable implementation or passing deployment is implied.
# S03-19 data tier overlay

[`ha-data`](ha-data/README.md) versions PostgreSQL standby and Kafka replication
settings with PodDisruptionBudgets. It renders configuration and PDBs only; it
does not deploy StatefulSets or prove host-level availability. S03-23 must
integrate the values with real workloads and verify recovery on the designated
host.
