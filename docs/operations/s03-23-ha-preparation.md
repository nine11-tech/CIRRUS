# S03-23 failover preparation (#60)

This is preparation for the designated host, not deployment or acceptance. The
existing [HA chart](../../infrastructure/kubernetes/ha-data/README.md) renders
settings and PDBs only. It does not create a primary, standby, brokers, Services,
PVCs or TLS identities. The release chart still runs PostgreSQL x1 and Kafka x1.
R5 owns release-chart integration; agree on the workload design and a capacity
plan before enabling a separate HA profile. Do not apply the prototype PDBs as
if they protected release-chart workloads.

## Capacity and deployment decisions

On 2026-12-27 the S03-23 branch was merged with `origin/dev` at `64124b5`.
The focused S03-19 and S03-23 Python tests passed (20 tests) in local WSL;
`git diff --check origin/dev...HEAD` passed. These do not exercise deployable
HA workloads. Helm and the Docker WSL integration were unavailable for a new
lint or render. The earlier isolated PostgreSQL, Kafka and Helm observations
below remain historical results, not tests of this merged head.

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

The existing command models a different, simultaneous scenario: it renders the release fixture and uses the release placement checker
to model PostgreSQL 2 x 512 MiB and Kafka 3 x 768 MiB, with CPU requests of
100m and 250m per pod. The current resource-only scenario includes release
Jobs, init-container peaks, reservations, recognition scale cap and the 1 GiB
node reserve. On the current dev fixture it reports **5,952 MiB**, exceeding
the general worker's **5,120 MiB** allowance by **832 MiB**. The proposed
Attendance finalizer in #205 adds 128 MiB if its current chart values are used;
that is a separate unrendered estimate, not included in the 5,952 MiB. Re-run
with the actual candidate values after integration. These are configured
limits, not measured memory or proof that Kafka's proposed 384m heap fits. This
simultaneous-stack result must not be used to reject the approved isolated rehearsal.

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

## Isolated preparation

Run as a non-root Linux user with local PostgreSQL 18 tools; no existing DSN,
server, data directory or shared deployment is used:

```sh
python3 -m scripts.checks.s03_23_attendance_rehearsal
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
chart, real Kafka TLS or the designated cluster.

On 2026-12-26 an isolated Ubuntu WSL x86-64 run with PostgreSQL 18.7
completed the Attendance rehearsal. The fixture commit LSN was `0/3026440`;
the standby replay LSN before primary stop was `0/302ACF8`. The ordered
session/roster comparison passed after promotion in 0.259 s from primary stop.
The runner reported successful cleanup. This is one synthetic run, not a
latency target or a guarantee about unreplayed commits.

The same day the isolated three-broker Kafka Compose rehearsal exited 0.
Broker 1 led the synthetic partition and was stopped; broker 2 became leader
with ISR 2,3. A third fixture was acknowledged while broker 1 was down. All
three records were consumed at offsets 0, 1 and 2, then rechecked after ISR
returned to 1,2,3. Measured election was 7.285 s, stop through verified
consumption 20.156 s, and restart to ISR restoration 17.240 s. The runner
reported successful cleanup of its unique project. These timings do not
measure release-chart TLS, the designated host or application job completion.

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
