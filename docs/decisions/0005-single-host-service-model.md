# ADR 0005 — Single-host service models and workload placement

Status: accepted design for S01-16; deployment remains unverified.

## Decision

The teacher-facing CIRRUS application is SaaS functionality built by the team.
OpenStack exposes IaaS. The self-managed k3s, PostgreSQL, Kafka and observability
stacks provide PaaS-like internal capabilities, but are not falsely described as a
managed provider PaaS. Terraform is IaaS provisioning tooling rather than an
end-user service. The complete mapping and justifications are encoded in
`infrastructure/architecture/single-host-plan.json` and checked in CI.

The designated 64 GiB/16-thread laptop targets a 34 GiB/12-vCPU Ubuntu DevStack
VM. The currently observed 32 GiB/8-vCPU VM therefore requires an explicit resize
before this architecture can be deployed. Inside the resized VM,
Nova hosts three k3s guests: a 4 GiB/2-vCPU server, a 6 GiB/2-vCPU general worker,
and an 8 GiB/4-vCPU recognition worker. DevStack and its host receive 9 GiB; 5 GiB
stays protected, and the remaining 2 GiB is unallocated margin. Four vCPUs are
reserved for Ubuntu and OpenStack, so the eight guest vCPUs do not rely on CPU
overcommit. The proposed RAM gate uses at least 32,768 MiB visible inside Linux, not the
nominal VM size: the 27 GiB planned allocation then leaves the full 5 GiB reserve
and at least 15% visible headroom. This is a proposed budget, not team approval or
measured runtime proof. S01-18 must
re-check both budgets before deployment and reduce workloads rather than consume
the reserve.

PostgreSQL and one Kafka broker run as self-managed stateful workloads on the
general worker with planned local-path volumes on the Nova guest root disk. These are
intended to survive pod restarts and a reboot of the same VM, but have not been tested;
the initial single-node design does not claim survival
of VM deletion or replacement. Before replacement, synthetic demo data is exported
to private Swift; later backup/restore and replicated-storage work must provide the
real recovery evidence. APIs, UI, notifications and observability also use that
worker. Its 6 GiB envelope and the recognition worker's 8 GiB envelope include k3s
and workload overhead but remain provisional until S01-18 measures idle use and an
S01-04/S04-09 model peak. Recognition may scale only within that measured capacity.
The k3s server is not used for application workloads. This single physical failure
domain cannot establish infrastructure HA. The operations plan records provisional
per-workload allowances and single-replica/concurrency assumptions for measurement.

Pinned model weights originate in a private Swift container with immutable revision
and SHA-256 metadata. An init step verifies and caches them on ephemeral recognition
storage; weights are not baked into Git or Terraform state. Photos remain separate
private Swift objects and Kafka carries references only.

## Ownership boundaries

Terraform owns tenant networking, security groups, Swift containers and Heat stack
invocation. Heat owns Nova guest topology. Kubernetes owns workloads and persistent
volume claims. No resource is declared by two layers.

## Consequences

The layout is reproducible and respects the current constrained host, but PostgreSQL,
Kafka and the control plane remain single instances for the local demonstration.
Application replicas test recovery behavior only; production-grade HA would require
multiple physical failure domains and a revised capacity plan.
