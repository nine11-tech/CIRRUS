# S03-23 failover preparation (#60)

This is preparation for the designated host, not deployment or acceptance. The
existing [HA chart](../../infrastructure/kubernetes/ha-data/README.md) renders
settings and PDBs only. It does not create a primary, standby, brokers, Services,
PVCs or TLS identities. The release chart still runs PostgreSQL x1 and Kafka x1.
R5 owns release-chart integration; agree on the workload design and a capacity
plan before enabling a separate HA profile. Do not apply the prototype PDBs as
if they protected release-chart workloads.

## Capacity and deployment decisions

See [S03-23 evidence](../evidence/sprint-3/S03-23.md) for dated observations.

From a trusted checkout with the pinned Helm image available, run:

```sh
python3 -m scripts.checks.s03_23_budget
```

The team approved a separate HA rehearsal with application workloads stopped.
The HA data containers proposed below total **3,328 MiB** in memory limits
(2 × 512 + 3 × 768). This is not a complete node budget: inventory any Jobs,
init-container peaks, reservations, other remaining workloads and node overhead
in the actual rehearsal render and host before deciding whether it fits. It is
also not a measurement of working-set memory or proof of deployability.

The command reads the HA overlay, renders the supplied release values, and reports
both the full stack and the HA window. It counts remaining Jobs, init-container
peaks, reservations and the 1 GiB node reserve. Pause the recognition ScaledObject
before scaling applications down. Add each application needed during the window
with `--require-workload NAME`; the direct synthetic database and Kafka checks
need no application Deployment. Compare the render with the actual host inventory.
Ismail's #205 planning estimate is 3,328 MiB for data, 640 MiB for Jobs and
512 MiB reservation: **4,480 of 5,120 MiB**, leaving 640 MiB. A 2026-12-28 native Helm render of the release fixture confirmed this
resource-only estimate; the final deployed HA render and measured memory are
still unverified. The full stack
estimate with #205 is 6,080 MiB. January 4 is proposed, not confirmed; do not
interrupt the January 3 #61 x1/x1 integration deployment.

The HA implementation still needs reviewed, digest-pinned workload wiring:
dedicated persistent volumes and stable identities; PostgreSQL streaming
bootstrap, protected replication credentials and verified TLS; an explicitly
fenced single-writer Service and tested manual promotion; and three distinct
KRaft node IDs, peer Services, controller and broker TLS identities, and
verified client connections. A multi-broker controller listener cannot use the
release's current loopback-only plaintext controller. The topic Job and existing
topics must be reconciled to RF=3 and minISR=2, with `acks=all` checked for the
actual producers. A changed default does not migrate existing topics. Confirm
certificate SANs, storage behavior, secret access and images on target CPUs.
Neither render nor a PDB proves data replication, fencing or fault tolerance.

R3 owns this runbook, Attendance/PostgreSQL checks and evidence; R5 owns the
opt-in HA chart wiring and R2 coordinates the window with the authorized
operator (Khalid). Keep the January 3 #61 x1/x1 profile
unchanged. The January 4-or-later #60 window requires saved #61 evidence,
reviewed HA wiring, measured host headroom and operator confirmation, backups,
fencing and restoration readiness. Record and resolve these gates before any
failure injection.

## Isolated preparation

Run as a non-root Linux user with local PostgreSQL 18 tools; no existing DSN,
server, data directory or shared deployment is used:

```sh
make ha-attendance
make ha-kafka
```

The first command uses the existing isolated S03-19 runner, the unchanged
Attendance migration and a committed synthetic Attendance-owned fixture. It
checks the session and all six roster rows, including their order, against the
frozen roster before and after manual promotion. It captures commit and replay
LSNs, times recovery, stops its own temporary servers and removes its temporary
data only after confirmed shutdown. The isolated Kafka runner creates a unique
Compose project and topic, writes with `acks=all`, stops the elected leader,
writes while it is down, checks exact records and offsets, restores ISR and
verifies cleanup. These are local synthetic rehearsals, not tests of the release
chart, real Kafka TLS or the designated cluster. The post-#210 manual Compose
rehearsal reported by R5 is recorded in the evidence page; the exact
`make ha-kafka` and `make ha-attendance` runs later passed on `cea1aa1` as
[reported by R3](https://github.com/nine11-tech/CIRRUS/pull/206#issuecomment-8165175732).
Attendance recovery was 0.310 s; Kafka election, recovery through consumption
and ISR restoration were 14.704 s, 33.571 s and 40.352 s. The evidence page
separates those exact local runs, R5's manual rehearsal and the earlier
pre-#210 timings. None is a deployed-cluster result.

## Real-host evidence and recovery plan

Before any fault, R2/R5 and the operator must agree a window, identify an
isolated synthetic workload and host, verify backups and restore ownership,
confirm an independent recovery path and record who can stop the exercise.
Stop if health, storage, role ownership, recovery capability, TLS verification,
or isolation is uncertain. No failures may be injected into a shared deployment
without the agreed window and a verified recovery plan.

Record the candidate commit, target CPU and actual image digests, topology,
effective limits and observed peak memory, storage and pod placement. Record
the protected role names and grants without DSNs or credentials. Capture the
exact synthetic Attendance rows and their ordering from the primary before the
fault, with a commit LSN; capture the standby replay LSN and equality before
promotion. Independently confirm the old primary is fenced from writes and
cannot restart as a writer. Only then may the authorized operator promote the
selected standby and change the writer endpoint. Capture the same rows after
promotion, any rejected writes and elapsed time from failure to verified
read/write recovery. Rebuild or rejoin the former primary only after its role
and data safety are verified.

For Kafka, capture the original leaders, replica assignments and ISR for the
selected synthetic topic, confirmed producer acknowledgments and offsets. Stop
one elected broker only in the approved isolated exercise; observe a different
leader, verify the remaining ISR and a write during the outage, then compare
all committed synthetic records and offsets. Restart the broker, verify ISR
recovery and consume again. Record election, write, recovery and ISR timings,
failures, rollback and cleanup. Separately verify application job reconciliation;
broker offset continuity alone is not proof of completed Attendance work.

Never record passwords, DSNs, tokens, photographs, embeddings or private keys.
Keep evidence in the controlled untracked location described in
[release acceptance](release-acceptance.md). PostgreSQL replication is
asynchronous unless separately configured and verified: acknowledged writes
not replayed by the standby can be lost. A passing fixture exercise is not a
zero-RPO guarantee. All replicas on one host or shared storage retain the same
host and storage failure domain. Leave #60 open until its real-host acceptance
criteria have observed evidence.
