# Host readiness probe

S01-05 uses a read-only probe to separate host capacity from later DevStack deployment evidence.
The budget is stored in `config/host-readiness-budget.json` and remains provisional until S01-18
records the team-approved powerful-PC allocation.

The default S01-05 budget predates the S01-16 proposal: its READY result does not
establish readiness for that architecture. To evaluate the proposed 12-vCPU,
32,768 MiB visible-RAM plan, use the separate S01-16 budget below. Its 9 GiB
DevStack and 18 GiB guest reservations leave at least 5 GiB at the minimum;
the 15% test remains active. The 100 GiB disk threshold in both budgets is not a
validated sizing for images, volumes, model cache, snapshots and backup, and it
is no longer the capacity gate. On 2026-12-20 R1 replaced it with the
per-operation check in the
[S01-18 storage capacity rule](../sprints/S01-18-integration-coordination.md#storage-capacity-rule).
A `disk_budget` failure from that value alone does not decide whether a heavy
operation may start. Changing the probe and budgets is a separate change.

On the resized target, measure the current free space on the physical disk backing
the VM, convert to GiB, and replace the example value before running:

```sh
mkdir -p .local
python3 scripts/checks/preflight.py --budget config/host-readiness-s01-16-proposed.json \
  --physical-free-gib 114 --enforce --output .local/s01-16-readiness.json
```

Inspect the sanitized report's observed vCPU and Linux-visible total RAM, effective
storage and planned headroom. Confirm VMware's configured allocation separately:
the Linux probe cannot prove that VMware is configured with exactly 34 GiB. Record
the actual date, physical free-space source and results; do not publish the example
value as a new measurement. S01-18 must approve the budget and confirm the machine,
owner and integration lead. No resize, live probe or deployment is asserted here.

Run the local host probe from the repository root:

```sh
python3 scripts/checks/preflight.py
```

The designated deployment target is an Ubuntu VM or bare-metal Linux host with systemd and KVM;
WSL is not supported for this gate. On a fresh host, create the configured data directory before
running the probe so its filesystem can be measured:

```sh
sudo install -d -o "$USER" -g "$USER" /opt/stack/data
```

For a thin-provisioned VM, supply free space from the physical backing disk. Guest free space alone
can be much larger than the real capacity available on the laptop:

```sh
python3 scripts/checks/preflight.py --physical-free-gib 114 --enforce --output .local/host-readiness.json
```

For a bare-metal host, select physical storage explicitly; no separate physical-backing value is
required:

```sh
python3 scripts/checks/preflight.py --storage-backing-type physical --enforce \
  --output .local/host-readiness.json
```

The probe blocks Linux hosts that miss the configured vCPU, RAM, current or planned RAM-headroom,
effective-storage, systemd or nested-virtualization requirements. Planned RAM subtracts explicit
control-plane and Nova-guest reservations before checking the required 15% headroom.

Storage is measured at the configured DevStack data path, not only `/`. For a thin-provisioned VM,
effective capacity is the lower of data-path free space and operator-supplied physical-backing free
space. Missing physical capacity or an unavailable data path blocks readiness instead of producing an
unverified pass. A saved profile must name the same data path as the effective budget; otherwise its
capacity evidence is rejected. An intentional `--data-path /absolute/path` override replaces the
effective budget path for that run and is recorded in the sanitized report.

Nested virtualization requires exposed `vmx`/`svm` flags and a bounded same-user functional probe
that opens `/dev/kvm`, verifies `KVM_GET_API_VERSION`, creates an empty VM descriptor with
`KVM_CREATE_VM`, and closes it. Device existence or `kvm-ok` alone is insufficient. Saved profiles
and budgets are schema-
validated, invalid values fail with a controlled message, and generated reports independently
allowlist budget, host and tool fields. Unknown budget/profile content is never copied into evidence;
optional copied host fields must also have their expected scalar types.
Live storage retains its raw precision for threshold comparisons and is rounded only in reports.

Deterministic fixtures exercise both outcomes:

```sh
python3 scripts/checks/preflight.py --profile tests/fixtures/host-readiness/capable.json --enforce
python3 scripts/checks/preflight.py --profile tests/fixtures/host-readiness/undersized.json --enforce
```

A `READY` report means only that the host meets the selected capacity gate. It does not prove that
DevStack, Swift, Heat, Nova guests or the final CIRRUS deployment work. Real deployment evidence is
collected in later integration issues. Without `--enforce`, a blocked report remains informational so
ordinary developer setup works on smaller machines. The designated host gate uses `--enforce`, which
returns exit code 2 for a blocked profile.
