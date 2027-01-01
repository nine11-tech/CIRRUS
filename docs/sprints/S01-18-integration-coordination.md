# S01-18 · Integration host, capacity and booking

R1 owns this 1-point coordination issue, with R2 and R5 supporting. The canonical dependency is [S01-15](S01-15-registration-and-calendar.md). GitHub issue #15 is closed, and its documentation supports both original criteria. [GitHub issue #18](https://github.com/nine11-tech/CIRRUS/issues/18) · [Canonical roadmap](../../roadmap.html#s01-18)

R1 reports that on 2026-12-04 the team approved the designated integration host, responsibilities, resource budget, original bookings, backup strategy and flexible sprint planning.

## Integration host and responsibilities

Khalid (R2) owns the physical PC and its DevStack VM and leads technical integration. Abderrahmane (R1) owns coordination and acceptance.

The Windows PC has an AMD Ryzen 7 PRO 7840U (8 cores / 16 threads) and 64 GB of RAM. The VMware Ubuntu VM is configured with 34 GiB RAM and 12 vCPUs. Linux reported 34,013.38 MiB of visible RAM. R2 verified KVM API version 12 and successful `KVM_CREATE_VM` as the regular DevStack account. [R2 host verification](https://github.com/nine11-tech/CIRRUS/issues/18#issuecomment-7420069408) · [S01-05 readiness evidence merged in PR #118](https://github.com/nine11-tech/CIRRUS/pull/118)

The historical Windows measurement on 2026-12-04 was 106.46 GiB of physical free storage, 6.46 GiB above the 100 GiB minimum then in force. A subsequent PowerShell reading was 113,270,718,464 bytes (105.49 GiB), with its observation date unconfirmed. R2 supplied a C: drive reading on 2026-12-06: 110,555,688,960 bytes (102.96 GiB), leaving approximately 2.96 GiB above that minimum. The exact capture time was not provided. The continuous 100 GiB minimum was retired on 2026-12-20 and replaced by the [storage capacity rule](#storage-capacity-rule) below. This measurement alone does not establish snapshot or deployment safety. [R2 storage chronology review](https://github.com/nine11-tech/CIRRUS/pull/125#pullrequestreview-6207501634) · [R2 latest storage update](https://github.com/nine11-tech/CIRRUS/pull/125#issuecomment-7449729545). The thin-provisioned Ubuntu guest reported 437.89 GiB free at the DevStack data path. Use the physical backing measurement for capacity decisions. Total physical disk capacity and the backing-volume layout and snapshot location still need confirmation. Khalid will remeasure free space on the relevant physical backing storage before deployment and again before snapshot creation, accounting for expected disk and snapshot growth. [2026-12-04 live probe](../evidence/sprint-1/S01-05-live-2026-12-04.json)

## Storage capacity rule

**Decision, 2026-12-20.** The continuous 100 GiB free-space floor is replaced by a check before each heavy operation, with a 20 GiB protected reserve. Khalid proposed the change, Ismail supported it and R1 approved it. [Khalid's proposal (#37, 2026-12-19)](https://github.com/nine11-tech/CIRRUS/issues/37#issuecomment-7869011534) · [Ismail's support (#35, 2026-12-18)](https://github.com/nine11-tech/CIRRUS/issues/35#issuecomment-7852849048) · [R1 approval (#37, 2026-12-20)](https://github.com/nine11-tech/CIRRUS/issues/37#issuecomment-7885010242)

Khalid (R2) owns this check, as owner of the physical PC and its VM.

Heavy operations are a DevStack rebuild, an image upload, a VM snapshot, a Kafka, PostgreSQL or model workload, and a live checkpoint run. Read-only work, such as probes, inspection, reviews and documentation, is exempt and may proceed at any free-space level.

Before each heavy operation:

1. **Read the host.** Immediately before starting, read the physical free bytes on the Windows volume that stores the VM disk and snapshots, for example `Get-Date -Format o; Get-Volume -DriveLetter C | Select-Object DriveLetter, SizeRemaining, Size`. Record the value in bytes with the timestamp. Guest free space does not count.
2. **Estimate the growth.** Estimate in bytes what the operation adds: VM memory backing files, snapshot files (state the snapshot size if one is taken), thin-disk writes, images and caches, and logs.
3. **Set the rollback headroom.** State in bytes the extra space needed to undo the operation, for example to revert a snapshot or to keep the previous image while uploading a new one. Record 0 only with a reason.
4. **Decide.** Proceed only if free bytes ≥ estimate + 20 GiB reserve (21,474,836,480 bytes) + rollback headroom. Otherwise the operation does not start.
5. **Record.** Put the reading, timestamp, estimate, reserve, rollback headroom and decision in that operation's run evidence.

The reserve sits under each operation's estimate. It is not a free-space level to maintain between operations.

The VMware crash review is a separate open gate. Its findings, including the rotated logs, must be reported before the live run, whatever the capacity check shows.

**This does not declare the host ready.** The latest reading is 81,907,732,480 bytes (about 76.3 GiB) free on C:, reported on 2026-12-18 and cited again on 2026-12-19. It is an observation, not a go decision for any operation. HTTPS setup and the VMware crash review are still open. [2026-12-18 reading](https://github.com/nine11-tech/CIRRUS/issues/35#issuecomment-7852774715)

The `disk_budget` check in `scripts/checks/preflight.py` still reads `minimum_effective_free_disk_gib: 100` from both host-readiness budgets in `config/`. That value is no longer the capacity gate, and a `disk_budget` failure from it alone does not decide whether an operation may start. Changing the probe and budgets is a separate change.

## Approved resource budget

| Component | RAM | vCPU |
| --- | ---: | ---: |
| Ubuntu + DevStack | 9 GiB | 4 |
| Control node | 4 GiB | 2 |
| General worker | 6 GiB | 2 |
| Recognition worker | 8 GiB | 4 |
| **Total** | **27 GiB** | **12** |

The allocation leaves 18.71% of measured Linux-visible RAM unallocated, above the 15% minimum. That headroom includes the 5 GiB protected reserve, which stays unscheduled. The minimum Linux-visible RAM is 32,768 MiB. This approval applies to the capacity plan. Runtime utilization and successful DevStack, Cinder/iSCSI, Nova guest and application deployment still require separate evidence. [S01-16 resource plan](../operations/single-host-architecture.md) · [S01-05 host-readiness evidence](../evidence/sprint-1/S01-05.md)

## Integration calendar

R1 reports that the team approved the original S02, S03 and S04 bookings for 2026-12-20, 2027-01-10 and 2027-01-31, respectively. The original proposal recorded a 20:00–23:00 Africa/Casablanca window. The official soutenance on 2027-01-15 makes the original S04 booking too late for final integration. The confirmed Cloud TP exam on 2026-12-11 remains clear of mandatory integration sessions. [Original booking proposal](https://github.com/nine11-tech/CIRRUS/issues/18#issuecomment-7421369210) · [Academic calendar](S01-15-registration-and-calendar.md#academic-calendar)

R1 confirms that the team approved the exact sprint boundaries and the revised integration calendar on 2026-12-04. The revised calendar supersedes the original bookings and retains the S02 date. The approved integration sessions run from 20:00 to 23:00 Africa/Casablanca.

| Milestone | Date | Status |
| --- | --- | --- |
| S02 integration | 2026-12-20 | Approved |
| S03 integration | 2027-01-03 | Approved |
| S04 integration | 2027-01-10 | Approved |
| Final validation and academic deliverables | 2027-01-11 through 2027-01-14 | Approved |
| Official soutenance | 2027-01-15 | Confirmed by R1 |

Final preparation covers validation, the report, user guide, presentation, demo video and rehearsal. Planning remains flexible, and implementation and integration may finish earlier if prerequisites are ready. Q03 records the approved sprint start and end dates. [Sprint planning](S01-15-registration-and-calendar.md#sprint-planning)

## Demo backup and recovery

The approved fallback uses a known-good VM snapshot and an offline recording of the synthetic demo. Khalid remeasures physical free storage before deployment and snapshot creation. Snapshot creation, recording availability and successful restoration still require evidence.

1. Identify the known-good snapshot by its recorded identifier, date and last verified application state. Obtain Khalid’s authorization before restoring.
2. Pause writes and preserve any newer data or configuration needed after recovery through an authorized export or backup. Verify those copies before reverting the VM.
3. Restore with Khalid using VMware’s snapshot controls. Once the VM boots, check OpenStack service and guest health, application readiness and the synthetic attendance flow through human review and P/A export.
4. If live recovery fails, use the offline demo recording.

## Acceptance status

| Canonical acceptance criterion | Local evidence status |
| --- | --- |
| Specs, owner and integration lead are named; nested virtualization confirmed | **Satisfied.** R1 records the physical and VM specs and named responsibilities. R2’s functional KVM check and PR #118 support nested virtualization and host capacity. |
| Per-guest RAM budget fits the host with ≥15% headroom; booking calendar covers S02, S03 and S04 checkpoints | **Satisfied.** The approved allocation leaves 18.71% planned RAM headroom. R1 reports that the team approved the revised bookings for all three checkpoints on 2026-12-04. |

Both S01-18 criteria are satisfied. S01-15 fulfills the canonical dependency for this coordination deliverable. Snapshot creation, restoration and live deployment remain operational follow-up.
