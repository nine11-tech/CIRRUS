# Replica recovery and scaling bounds (S04-02)

A synthetic sample workload used to test what Kubernetes replicas and the KEDA bounds
actually do on the CIRRUS single-host design, and what they do not do.

- [sample-workload.yaml](sample-workload.yaml): a `cirrus-replica-sample` Deployment and
  Service. Each pod is a static Python HTTP server over an empty directory. It has no data,
  no environment, no volumes and no Secret, and it runs as non-root with a read-only root
  filesystem. The image is `images.python` from `infrastructure/versions.toml`, pinned by
  digest. It has as many replicas as the recognition `maxReplicaCount` (3).
- [sample-scaledobject.yaml](sample-scaledobject.yaml): a KEDA `ScaledObject` for the
  sample. `minReplicaCount`, `maxReplicaCount`, `pollingInterval`, `cooldownPeriod` and the
  HPA behavior are copied exactly from
  [recognition-scaledobject.yaml](../autoscaling/recognition-scaledobject.yaml); the check
  fails if they differ. Its trigger is `kubernetes-workload`: one replica per pod labelled
  `replica-recovery.cirrus/role=load`, so scaling can be driven without a Kafka broker.

Both files are YAML in JSON flow style, like the S03-13 ScaledObject, so the stdlib checks
read them and `kubectl` accepts them unchanged.

```sh
make replica-recovery-check                       # manifests, recorded run, documents, kubeconform
python3 -m unittest tests.test_replica_recovery -v
make replica-recovery-live                        # ~15 min, needs Docker and network
```

## What the live run does

`scripts/kubernetes/replica_recovery_live.py` starts one throwaway k3s container (the
digest-pinned `images.k3s`, as in the S03-13 live check) and applies the sample.

| Scenario | Action | Passes when | Limit |
| --- | --- | --- | ---: |
| `delete-one` | delete one of 3 pods | 3 Ready again with a new pod; the other 2 stay Ready throughout | 60 s |
| `delete-all` | delete all 3 pods at once | 3 Ready again, all new pods | 120 s |
| `kill-process` | `kill -9` the server process from the node | same pod, restart count up, 3 Ready | 60 s |
| `node-restart` | `docker stop` then `docker start` the only node | API unreachable while stopped; 3 Ready after the start | 300 s |
| `idle` (KEDA) | no load pods | stays at `minReplicaCount` 1 | — |
| burst (KEDA) | 5 load pods, more than the maximum | reaches `maxReplicaCount` 3, never above | — |
| `delete-at-max` | delete one pod at 3 replicas | KEDA still holds 3; the other 2 stay Ready | 60 s |
| drained (KEDA) | load pods removed | back to 1, not inside the 120 s window and within 300 s | — |
| `delete-at-min` | delete the single pod at 1 replica | 1 Ready again (an outage until then) | 60 s |
| partial (KEDA) | 2 load pods | exactly 2 replicas | — |

Every sample is written to a JSON report and judged by
`scripts/checks/replica_recovery.py`. The committed run is
[docs/evidence/sprint-4/S04-02-live.json](../../../docs/evidence/sprint-4/S04-02-live.json).
`make replica-recovery-check` fails if that report fails a rule or was recorded with other
bounds than the manifests have now.

## Limitations

These are limitations of the design, not gaps that more replicas would close.

- **One physical host.** k3s, all its guests and every replica run on one laptop: the
  DevStack VM with its three Nova guests (ADR 0005). A failure of that node, its disk, its
  power or its network takes down every replica of every service at once. The
  `node-restart` scenario shows this directly: while the only node is stopped, nothing
  answers. Service comes back only when the same node comes back.
- **Replicas cover pod and process failure only.** A crashed process or a deleted or
  evicted pod is replaced on the same node, and the other replicas keep serving meanwhile.
  This is the only kind of failure they cover.
- **Stateful services are single instances.** PostgreSQL, the Kafka broker and the k3s
  control plane are one instance each. Their pods restart, but their data lives on the
  guest's local disk (local-path volumes) and is lost with that disk.
- **At `minReplicaCount` 1 a pod failure is an outage.** When KEDA has scaled recognition
  down to one replica, losing that pod stops recognition until it is replaced
  (`delete-at-min`).
- **The live run is not the DevStack cluster.** It ran on a single k3s container in Docker
  Desktop with a tiny synthetic workload, not on the Nova guests with the real services and
  the real model. Recovery times on the target will differ.

The CIRRUS deployment is therefore not highly available, and these checks do not claim it.
Infrastructure HA would need several physical failure domains, replicated storage and a
revised capacity plan.
