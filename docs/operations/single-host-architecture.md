# Single-host cloud plan

Run the offline guard with:

```sh
make architecture-plan
python3 -m unittest tests.test_architecture_plan -v
```

The checked target proposes a 34 GiB/12-vCPU DevStack VM. On 2026-12-04, Linux
reported 12 vCPUs and 34,013.38 MiB visible RAM; the S01-05 live probe passed the
proposed host-capacity gate. The team must still approve the budget through S01-18,
and the separate OpenStack storage and guest checks must pass before provisioning.
The target allocation is:

| Consumer | RAM | vCPU | Purpose |
| --- | ---: | ---: | --- |
| k3s control guest | 4 GiB | 2 | API/server only; no application workloads |
| general worker guest | 6 GiB | 2 | PostgreSQL, Kafka, APIs, UI and observability |
| recognition worker guest | 8 GiB | 4 | CPU inference and verified ephemeral model cache |
| Ubuntu + DevStack services | 9 GiB | 4 | OpenStack control/data services and CPU reserve |
| protected reserve | 5 GiB | — | visible-memory headroom; never scheduled |
| additional VM margin | 2 GiB | — | unallocated nominal margin |

The planned allocations consume 27 GiB. Linux must report at least 32,768 MiB usable
inside the VM to retain both the full 5 GiB reserve and at least 15% headroom; nominal VM RAM is
not accepted as evidence. The VM uses 12 of the laptop's 16 hardware threads, and
the Nova guests use eight of those 12 vCPUs, leaving four for Ubuntu and OpenStack
without overcommit. The validator requires at least 64 GiB and 16 threads on the
physical host, a VM of at least 34 GiB, and nominal headroom of 30 GiB and four
threads outside the VM. These are planning constraints, not measurements of free
Windows memory or a guarantee of CPU isolation.

The 6 GiB general-worker envelope includes one PostgreSQL instance, one Kafka
broker, the APIs/UI, observability and k3s overhead. The 8 GiB recognition envelope
includes k3s overhead, the pinned model and peak inference memory. These are design
limits, not measurements. S01-18 must measure idle DevStack (including every service
actually enabled), general-worker pressure and the S01-04 model peak. If any limit
fails, stop; do not silently shrink the reserve or add CPU/RAM overcommit.

For planning only, the initial general-worker envelope is 6,144 MiB: PostgreSQL
768, Kafka 1,536, APIs and notifications together 1,024, UI 256, observability
512, guest OS and k3s 1,024, and 1,024 unallocated for spikes. Assume one replica
of each service, one database and one broker; no HA is implied. The recognition
worker's 8,192 MiB estimate assigns 1,024 to OS/k3s, 2,048 to model and runtime,
3,072 to one inference process, and 2,048 for spikes. Start with one replica and
one concurrent inference job; cap the queue and do not scale replicas until measured.
These are unverified allowances, not configured limits or capacity guarantees.
Measure idle and peak RSS and guest/node pressure with synthetic workloads, including
the actual model, before accepting the topology. Rebudget if any allocation fails.

The proposed initial PostgreSQL and Kafka volumes use local paths on the general
Nova guest's root disk, ultimately backed by the DevStack VM's disk and its physical
host. This is a design target, not a deployed or tested storage implementation.
They are intended to survive pod restarts and reboot of the same guest; they do not
survive deletion or replacement of that guest or loss of the host disk. Heat changes
that replace guests (including changes to keypair or security group in the current
S02-03 proposal) must be treated as data loss risks. Export synthetic demo data to
private Swift before replacement and verify restore through future backup/restore work;
no backup or recovery has yet been demonstrated. No real biometric backup belongs in Git.

See [ADR 0005](../decisions/0005-single-host-service-model.md) for placement and
service-model decisions. Live Nova, k3s, PostgreSQL, Kafka and Swift proof belongs
to later sprint checkpoints.
