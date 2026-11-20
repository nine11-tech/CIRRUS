# Reproduction evidence gate
Current successful full deployments: 0/2. Each owner records local fixture and contract test evidence for their issues.
Record the designated host's OS, CPU, RAM, disk, KVM and Nova guest budget. For each clean deployment record the commit,
tool and model revisions, image digests, fixture checksum, commands, sanitized outputs, reviewed P/A result, rerun and teardown.
Both final runs remain NOT RUN. Sprint 2 and 3 integration checkpoints are separate from release acceptance.
Release gate: two clean deployments on the powerful PC pass all mandatory functional tests and frozen latency and throughput targets. Record the workload, sample count, p95 latency, photos per minute, peak RAM and errors.
No cloud cleanup automation exists yet; foundation cleanup removes only Python caches. Never run destructive cloud
cleanup against an unverified project/context. Future runbooks must include backup, rollback and scoped teardown.
