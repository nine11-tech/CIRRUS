# ADR 0005 — Single-host service models and workload placement

Status: accepted design for S01-16; deployment remains unverified.

## Decision

The teacher-facing CIRRUS application is SaaS functionality built by the team.
OpenStack exposes IaaS. The self-managed k3s, PostgreSQL, Kafka and observability
stacks provide PaaS-like internal capabilities, but are not falsely described as a
managed provider PaaS. Terraform is IaaS provisioning tooling rather than an
end-user service. The complete mapping and justifications are encoded in
`infrastructure/architecture/single-host-plan.json` and checked in CI.

The designated 64 GiB laptop runs a 32 GiB Ubuntu DevStack VM. Inside that VM,
Nova hosts three k3s guests: a 4 GiB/2-vCPU server, a 6 GiB/2-vCPU general worker,
and an 8 GiB/4-vCPU recognition worker. DevStack and its host receive 9 GiB; 5 GiB
(15.625%) stays reserved. This is a planning ceiling, not measured runtime proof.
S01-18 must re-check the budget before deployment and reduce workloads rather than
consume the reserve.

PostgreSQL and one Kafka broker run as self-managed stateful workloads on the
general worker with persistent volumes. APIs, UI, notifications and observability
also use that worker; recognition is isolated on its larger worker and may scale
only within measured capacity. The k3s server is not used for application workloads.
This single physical failure domain cannot establish infrastructure HA.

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
