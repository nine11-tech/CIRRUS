# ADR 0002 — Single-host cloud and independent development
Status: revised by the official CIRRUS roadmap.
The five developers complete owned issues on their individual PCs using synthetic fixtures and local service adapters. One designated powerful PC hosts DevStack and the Sprint 2, Sprint 3 and final integration runs.
Candidate baseline: dedicated Ubuntu 24.04 LTS Linux VM or host, with systemd and usable virtualization.
Official guidance calls Ubuntu 24.04 the most tested baseline:
https://docs.openstack.org/devstack/latest/
Configuration reference: https://docs.openstack.org/devstack/2026.1/configuration.html
DevStack may modify its host substantially: never install on the daily-use host without an isolation decision.
Release 2026.1 is a candidate only. Before installation freeze an exact tested DevStack commit and matching Heat plugin commit,
constraints and guest image checksums in S01-06. No installer is authorized by this scaffold.
ARM64, WSL2 and macOS developer PCs run the portable foundation and their role-specific tests where supported. The selected DevStack host must prove systemd, networking, KVM and Nova guest readiness before integration.
The S01-18 host budget reserves at least 15% RAM headroom for the host and cloud control services.
Terraform will own project networks, security groups, Swift containers and Heat stack invocation;
Heat will own guest compute topology. Never let both tools own the same resource. Kubernetes owns app workloads.
Single-node DevStack cannot demonstrate infrastructure HA; replicas only demonstrate application recovery.
