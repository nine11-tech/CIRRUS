# Host readiness probe

S01-05 uses a read-only probe to separate host capacity from later DevStack deployment evidence.
The budget is stored in `config/host-readiness-budget.json` and remains provisional until S01-18
records the team-approved powerful-PC allocation.

Run the local host probe from the repository root:

```sh
python3 scripts/checks/preflight.py
```

For a thin-provisioned VM, supply free space from the physical backing disk. Guest free space alone
can be much larger than the real capacity available on the laptop:

```sh
python3 scripts/checks/preflight.py --physical-free-gib 114 --enforce --output .local/host-readiness.json
```

The probe blocks Linux hosts that miss the configured vCPU, RAM, RAM-headroom, effective-storage,
systemd or nested-virtualization requirements. Effective storage is the lower of guest-visible free
space and operator-supplied physical backing free space. Missing physical capacity produces a warning
because a thin-provisioned virtual disk cannot prove its own backing capacity.

Deterministic fixtures exercise both outcomes:

```sh
python3 scripts/checks/preflight.py --profile tests/fixtures/host-readiness/capable.json
python3 scripts/checks/preflight.py --profile tests/fixtures/host-readiness/undersized.json
```

A `READY` report means only that the host meets the selected capacity gate. It does not prove that
DevStack, Swift, Heat, Nova guests or the final CIRRUS deployment work. Real deployment evidence is
collected in later integration issues. Without `--enforce`, a blocked report remains informational so
ordinary developer setup works on smaller machines. The designated host gate uses `--enforce`, which
returns exit code 2 for a blocked profile.
