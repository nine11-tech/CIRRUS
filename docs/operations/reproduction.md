# Reproduction evidence gate
Current successful full deployments: 0/5. Each member uses a separate local DevStack.
Record for R1–R5: anonymized role, host OS, CPU, Linux guest/hypervisor, systemd, KVM, RAM/disk,
commit, tool/version manifest, DevStack/plugin commits, image digests, model checksum, synthetic fixture checksum,
commands, sanitized outputs, expected/actual P/A, rerun/idempotency and teardown results.
All five rows remain NOT RUN. Readiness is distinct from successful provisioning or end-to-end acceptance.
Release gate: 5/5 independent clean-start runs pass the same fixture assertions. Compare performance separately.
No cloud cleanup automation exists yet; foundation cleanup removes only Python caches. Never run destructive cloud
cleanup against an unverified project/context. Future runbooks must include backup, rollback and scoped teardown.
