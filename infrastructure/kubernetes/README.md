# infrastructure/kubernetes

S03-12's [guest bootstrap and fixture validation](../../docs/operations/k3s-bootstrap.md)
is available separately from application workloads. Its offline results do not
claim an installed cluster.

SCAFFOLDED — Application workloads; manifests pending target cluster selection.
No runnable implementation or passing deployment is implied.

Exceptions: [autoscaling/](autoscaling/) holds the S03-13 recognition KEDA ScaledObject,
checked offline by `make autoscaling-check`. It is ready to be included in the S03-11 chart.
[replica-recovery/](replica-recovery/) holds the S04-02 synthetic sample workload for replica
recovery and scaling-bound checks (`make replica-recovery-check`), and the single-host limits.
