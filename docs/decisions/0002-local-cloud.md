# ADR 0002 — Independent local clouds and provisioning ownership
Status: proposed host baseline, accepted isolation boundary.
Each of five developers owns a local Linux DevStack installation. Portable application tooling runs separately.
Candidate baseline: dedicated Ubuntu 24.04 LTS Linux VM or host, with systemd and usable virtualization.
Official guidance calls Ubuntu 24.04 the most tested baseline:
https://docs.openstack.org/devstack/latest/
Configuration reference: https://docs.openstack.org/devstack/2026.1/configuration.html
DevStack may modify its host substantially: never install on the daily-use host without an isolation decision.
Release 2026.1 is a candidate only. Before installation freeze an exact tested DevStack commit and matching Heat plugin commit,
constraints and guest image checksums in S01-06. No installer is authorized by this scaffold.
ARM64, WSL2 networking/systemd/nested virtualization and macOS Linux guests require independent proof.
No verified fallback is available yet; QEMU software emulation is an experiment, not established parity.
If ARM64 cannot meet the baseline, test a dedicated LOCAL Linux VM on that developer's own computer;
if that also fails, record a delivery blocker. A remote/shared cloud is not a substitute.
Terraform will own project networks, security groups, Swift containers and Heat stack invocation;
Heat will own guest compute topology. Never let both tools own the same resource. Kubernetes owns app workloads.
Single-node DevStack cannot demonstrate infrastructure HA; replicas only demonstrate application recovery.
