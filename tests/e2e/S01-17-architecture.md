# S01-17 — Architecture diagram v1

Local design evidence for issue #17, based on merged `dev` at
`6180fa43d6d9a71ea10bdb96aa757d95101dcd85`. The canonical owner is R1, with
R2 and R5 supporting. The dependencies are S01-08 and S01-16. The diagrams
use the S01-16 design merged into `dev`. The prior evidence records issue
#16 as open, and its issue status was not rechecked during this local pass.
Final S01-17 acceptance remains pending dependency confirmation, native
verification of the changed functional diagram, and repository review. Runtime
deployment verification remains pending.

## Deliverables

| View | Draw.io source for Git | SVG for Git | Local PNG export (ignored) |
| --- | --- | --- | --- |
| Functional | [Draw.io](../../apps/web/architecture/functional.drawio) | [SVG](../../apps/web/architecture/functional.svg) | `apps/web/architecture/functional.png` (3328 × 2360) |
| Deployment | [Draw.io](../../apps/web/architecture/deployment.drawio) | [SVG](../../apps/web/architecture/deployment.svg) | `apps/web/architecture/deployment.png` (3328 × 2112) |

This evidence file is the fifth proposed versioned deliverable.

## Acceptance traceability

| Canonical acceptance criterion | Diagram evidence and source |
| --- | --- |
| Diagram shows the five services, gateway, all Kafka topics + DLQ, the review step, Swift and Keystone outside the cluster and K8s nodes as Nova VMs | **Functional** shows the planned gateway, all five service boundaries, scoped REST reads, mandatory human review and the four producer → topic → consumer → DLQ routes. **Deployment** places all six OpenStack services outside k3s and places the cluster on three named Nova VMs. [Canonical roadmap](../../roadmap.html#s01-17), [backlog mirror](../../docs/sprints/backlog.json), [HTTP and event contracts](../../contracts/README.md), [Kafka topic catalogue](../../infrastructure/kafka/topics.json), [single-host plan](../../infrastructure/architecture/single-host-plan.json) |
| Editable source is versioned and exports to high-resolution SVG/PNG | Each view has an uncompressed `mxGraphModel` with editable vertices, text and connectors, a paired vector SVG and a locally generated 2× PNG. See the native Draw.io verification below for the previous revision and the remaining functional check. |

| Boundary or flow | Source comparison |
| --- | --- |
| Teacher path, authorization and review | The teacher finds the official roster, binds the snapshot, uploads a session photo, follows a recognition job and reviews the reconciliation before finalizing and exporting P/A CSV. The official roster lookup uses `GET /modules/{module_id}/rosters/current`. Attendance verifies the official roster through authenticated Students REST before binding its copy and fetches the protected recognition result with `GET /results/{result_id}`. The attendance service checks that the review is current and that every absence has an explicit reason. The gateway's physical placement is unspecified. [Official brief](../../docs/source/requirements.docx), [brief text](../../docs/source/requirements.txt), [attendance rules](../../docs/domain/attendance-rules.md), [HTTP and event contracts](../../contracts/README.md) |
| Data ownership and failure paths | Keystone owns identity. Private Swift holds photo objects and model weights. PostgreSQL holds structured records and Swift references under separate service ownership. Kafka carries versioned references and limited metadata. `delivery.failed` is the envelope type used on the four consumer DLQs. Both notification consumer groups belong to the same service. [Architecture overview](../../docs/architecture/overview.md), [PostgreSQL ERD](../../docs/architecture/postgresql-schema.md), [Kafka topic catalogue](../../infrastructure/kafka/topics.json), [HTTP and event contracts](../../contracts/README.md) |
| Provisioning, resource totals and storage | Khalid's designated physical target is 64 GiB and 16 threads. The 34 GiB/12-vCPU VM budget assigns 18 GiB/8 vCPUs to the Nova guests and 9 GiB/4 vCPUs to Ubuntu and DevStack. It leaves 5 GiB protected and 2 GiB unallocated, with a 32,768 MiB visible-RAM gate. Terraform owns tenant network resources, Swift containers and Heat invocation. Heat owns the guests. Kubernetes owns workloads and PVCs. The general guest holds both planned local volumes. The recognition guest checks the pinned Swift model revision and SHA-256 before use and caches it on ephemeral storage. [Single-host plan](../../infrastructure/architecture/single-host-plan.json), [ADR 0005](../../docs/decisions/0005-single-host-service-model.md), [operations plan](../../docs/operations/single-host-architecture.md), [S01-16 evidence](../../docs/evidence/sprint-1/S01-16.md) |
| Availability | One physical failure domain covers DevStack and all k3s guests. The cluster has one control plane, one PostgreSQL instance and one Kafka broker. Local volumes target pod and same-guest restarts, with data-loss exposure on guest replacement and host disk loss. Resource limits and recovery behavior still require runtime evidence. [ADR 0005](../../docs/decisions/0005-single-host-service-model.md), [operations plan](../../docs/operations/single-host-architecture.md) |

## Edit and export

1. Open the `.drawio` file in Draw.io Desktop with DejaVu Sans available.
   Save edits to that source. Keep the full-page background rectangle, which
   sets the export bounds, and export the whole diagram.
2. Choose **File → Export as → SVG**. Set zoom to **100%** and the added
   border to **0**. Keep the background and clear any selection-only option.
   Save beside the source. Confirm the full canvas is 1664 × 1180 for
   functional or 1664 × 1056 for deployment.
3. Choose **File → Export as → PNG**. Use the same scope and background with
   zoom at **200%** and an added border of **0**. Save to the corresponding
   local PNG path above and confirm the pixel dimensions in the table.
4. Compare both exports with the editable source at full size. Include the
   connector labels, review gate, lower page edge, legend and footer in the
   inspection. Update the paired exports and evidence for each changed diagram.

The two PNGs are ignored local previews. The artifact audit flags them by
extension, image signature and binary content. The proposed Draw.io and SVG
files are UTF-8 XML and are eligible under the current audit.
[Git ignore rules](../../.gitignore), [artifact audit](../../scripts/checks/audit_clean_clone.py)

## Native Draw.io verification (R1-reported)

R1 reported that the previous revision of both diagrams passed all six manual
checks in native Draw.io. These results are R1's observations.

1. Both diagrams opened without errors.
2. Text and connectors were visible.
3. Individual components were editable.
4. Native SVG export worked.
5. Native PNG export worked at 200%.
6. Native exports matched their source diagrams.

Repeat and record all six checks on every changed diagram before final
acceptance. The changed functional diagram awaits that check. The deployment
source and SVG were retained byte for byte.

## Local validation

| Check | Observed result |
| --- | --- |
| XML and source-to-SVG comparison | Passed. Both Draw.io sources and SVGs parsed with `xmllint`. Local assertions checked cell IDs, parent and connector references, connector geometry, labels, service and cloud boundaries, the four Kafka routes and their DLQs, and the Nova allocations against the S01-16 plan. |
| Preview render and inspection | Both local PNGs were rendered from the paired SVGs with librsvg and Cairo at 2×. Inspection covered the full pages, connector labels, human review, the functional legend, and the deployment footer and margins. |
| `make validate` | Passed with the existing local Python tools and pinned Terraform. |
| `make test` | Passed with loopback access. The suite reported 578 tests with 53 opt-in skips. The sandboxed run could not create the Kafka fixture's loopback socket. |
| `make ci` | Locks, lint, secrets and tests passed with loopback and Docker access using the cached pinned lint images. The sandboxed run failed at lint and tests because it could not reach Docker or create the loopback socket. |
| Whitespace and evidence links | `git diff --check` and separate no-index checks for all five untracked deliverables passed. Evidence links resolve using the tracked tree plus the five deliverables. |
| Artifact and credential checks | All five proposed deliverables returned zero findings when scanned individually. The raw repository audit returned the same 61 existing findings with or without the five files. The CI credential check passed with the repository's existing allowlist. Both PNGs remain ignored and trigger the binary artifact policy when scanned directly. |

## Final native Draw.io verification — 2026-12-02

R1 manually verified the revised functional diagram:

- [x] Opens without errors.
- [x] All text and connectors are visible.
- [x] Individual components are editable.
- [x] Native SVG export works.
- [x] Native PNG export at 200% works.
- [x] Native exports match the revised diagram.

The deployment diagram passed the same six checks
during the previous manual verification. Its editable
source and SVG were subsequently reported unchanged.

These checks are R1-reported manual evidence.

Both editable Draw.io sources and their SVG exports
are intended for versioning. PNG exports remain
ignored local artifacts under the repository's
existing binary artifact policy.

Final acceptance remains pending S01-16 dependency
confirmation, independent peer review and hosted CI.
The diagrams describe planned architecture, not
verified deployed infrastructure.
