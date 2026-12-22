# infrastructure/kubernetes

S03-12's [guest bootstrap and fixture validation](../../docs/operations/k3s-bootstrap.md)
is available separately from application workloads. Its offline results do not
claim an installed cluster.

SCAFFOLDED — Application workloads; manifests pending target cluster selection.
No runnable implementation or passing deployment is implied.
Exceptions: [autoscaling/](autoscaling/) holds the S03-13 recognition KEDA ScaledObject,
checked offline by `make autoscaling-check`. It is ready to be included in the S03-11 chart.

# S03-19 data tier overlay

[`ha-data`](ha-data/README.md) versions PostgreSQL standby and Kafka replication
settings with PodDisruptionBudgets. It renders configuration and PDBs only; it
does not deploy StatefulSets or prove host-level availability. S03-23 must
integrate the values with real workloads and verify recovery on the designated
host.
