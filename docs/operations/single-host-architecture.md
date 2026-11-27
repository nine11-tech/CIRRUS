# Single-host cloud plan

Run the offline guard with:

```sh
make architecture-plan
python3 -m unittest tests.test_architecture_plan -v
```

The checked target requires a 34 GiB/12-vCPU DevStack VM. The current 32 GiB/8-vCPU
VM must be resized before provisioning. The target allocation is:

| Consumer | RAM | vCPU | Purpose |
| --- | ---: | ---: | --- |
| k3s control guest | 4 GiB | 2 | API/server only; no application workloads |
| general worker guest | 6 GiB | 2 | PostgreSQL, Kafka, APIs, UI and observability |
| recognition worker guest | 8 GiB | 4 | CPU inference and verified ephemeral model cache |
| Ubuntu + DevStack services | 9 GiB | 4 | OpenStack control/data services and CPU reserve |
| protected reserve | 5 GiB | — | visible-memory headroom; never scheduled |
| additional VM margin | 2 GiB | — | unallocated nominal margin |

The planned workloads consume 27 GiB. Linux must report at least 32,528 MiB usable
inside the VM so that at least 15% remains after that allocation; nominal VM RAM is
not accepted as evidence. The VM uses 12 of the laptop's 16 hardware threads, and
the Nova guests use eight of those 12 vCPUs, leaving four for Ubuntu and OpenStack
without overcommit. The 64 GiB physical laptop still retains 30 GiB for Windows and
the hypervisor outside the VM.

The 6 GiB general-worker envelope includes one PostgreSQL instance, one Kafka
broker, the APIs/UI, observability and k3s overhead. The 8 GiB recognition envelope
includes k3s overhead, the pinned model and peak inference memory. These are design
limits, not measurements. S01-18 must measure idle DevStack (including every service
actually enabled), general-worker pressure and the S01-04 model peak. If any limit
fails, stop; do not silently shrink the reserve or add CPU/RAM overcommit.

The initial PostgreSQL and Kafka persistent volumes survive pod restarts and a reboot
of the same guest. They do not claim survival after guest deletion/replacement.
Synthetic demo data must be exported to private Swift before replacement and restored
through the later backup/restore work; no real biometric backup belongs in Git.

See [ADR 0005](../decisions/0005-single-host-service-model.md) for placement and
service-model decisions. Live Nova, k3s, PostgreSQL, Kafka and Swift proof belongs
to later sprint checkpoints.
