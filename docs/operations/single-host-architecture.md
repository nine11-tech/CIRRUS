# Single-host cloud plan

Run the offline guard with:

```sh
make architecture-plan
python3 -m unittest tests.test_architecture_plan -v
```

The checked plan allocates the 32 GiB DevStack VM as follows:

| Consumer | RAM | vCPU | Purpose |
| --- | ---: | ---: | --- |
| k3s control guest | 4 GiB | 2 | API/server only; no application workloads |
| general worker guest | 6 GiB | 2 | PostgreSQL, Kafka, APIs, UI and observability |
| recognition worker guest | 8 GiB | 4 | CPU inference and verified ephemeral model cache |
| Ubuntu + DevStack services | 9 GiB | — | OpenStack control/data services |
| protected reserve | 5 GiB | — | 15.625% headroom; never scheduled |

The 64 GiB physical laptop still needs RAM for Windows and the hypervisor outside
the 32 GiB VM. The plan does not consume that external RAM. Before provisioning,
S01-18 must verify current free space, nested KVM, CPU pressure and the 5 GiB reserve.
If measurements fail, stop; do not silently shrink the reserve or add overcommit.

See [ADR 0005](../decisions/0005-single-host-service-model.md) for placement and
service-model decisions. Live Nova, k3s, PostgreSQL, Kafka and Swift proof belongs
to later sprint checkpoints.
