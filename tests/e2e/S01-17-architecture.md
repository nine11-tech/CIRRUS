# S01-17 — Architecture diagram v1

Local design evidence for issue #17, based on merged `dev` at
`fbff1abb8785bd98edb98f0f6456b7eaa0ac8591`. The canonical owner is R1, with
R2 and R5 supporting. The dependencies are S01-08 and S01-16. The diagrams
use the S01-16 design merged into `dev`. GitHub reported issue #16 as **OPEN**
when rechecked on December 2, 2026. R1 completed native Draw.io checks for the
earlier diagram revision on December 2. R1 subsequently completed all six native Draw.io checks
on the revised functional diagram on December 2, 2026. [S01-16 issue](https://github.com/nine11-tech/CIRRUS/issues/16)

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
| Editable source is versioned and exports to high-resolution SVG/PNG | Each view has an uncompressed `mxGraphModel` with editable vertices, text and connectors, a paired vector SVG and a locally generated 2× PNG. See the historical and current native Draw.io verification below. |

| Boundary or flow | Source comparison |
| --- | --- |
| Teacher path, authorization and review | The teacher finds the official roster, binds the snapshot, uploads a session photo, follows a recognition job and reviews the reconciliation before finalizing and exporting P/A CSV. The official roster lookup uses `GET /modules/{module_id}/rosters/current`. Attendance verifies the official roster through authenticated Students REST before binding its copy and fetches the protected recognition result with `GET /results/{result_id}`. The attendance service checks that the review is current and that every absence has an explicit reason. The gateway's physical placement is unspecified. [Official brief](../../docs/source/requirements.docx), [brief text](../../docs/source/requirements.txt), [attendance rules](../../docs/domain/attendance-rules.md), [HTTP and event contracts](../../contracts/README.md) |
| Data ownership and failure paths | Keystone owns identity. Private Swift holds photo objects and model weights. PostgreSQL holds structured records and Swift references under separate service ownership. Kafka carries versioned references and limited metadata. `delivery.failed` is the envelope type used on the four consumer DLQs. Both notification consumer groups belong to the same service. [Architecture overview](../../docs/architecture/overview.md), [PostgreSQL ERD](../../docs/architecture/postgresql-schema.md), [Kafka topic catalogue](../../infrastructure/kafka/topics.json), [HTTP and event contracts](../../contracts/README.md) |
| Provisioning, resource totals and storage | Khalid's designated physical target is 64 GiB and 16 threads. The 34 GiB/12-vCPU VM budget assigns 18 GiB/8 vCPUs to the Nova guests and 9 GiB/4 vCPUs to Ubuntu and DevStack. It leaves 5 GiB protected and 2 GiB unallocated, with a 32,768 MiB visible-RAM gate. Terraform owns tenant network resources, Swift containers and Heat invocation. Heat owns the guests. Kubernetes owns workloads and PVCs. The general guest holds both planned local volumes. The recognition guest checks the pinned Swift model revision and SHA-256 before use and caches it on ephemeral storage. [Single-host plan](../../infrastructure/architecture/single-host-plan.json), [ADR 0005](../../docs/decisions/0005-single-host-service-model.md), [operations plan](../../docs/operations/single-host-architecture.md), [S01-16 evidence](../../docs/evidence/sprint-1/S01-16.md) |
| Availability | One physical failure domain covers DevStack and all k3s guests. The cluster has one control plane, one PostgreSQL instance and one Kafka broker. Local volumes target pod and same-guest restarts, with data-loss exposure on guest replacement and host disk loss. Resource limits and recovery behavior still require runtime evidence. [ADR 0005](../../docs/decisions/0005-single-host-service-model.md), [operations plan](../../docs/operations/single-host-architecture.md) |
| Notification status read | The API Gateway sends `GET /requests/{notification_id}` to Notifications under the `/api/v1/notifications` prefix. The operation requires `notifications.read` for the resource module, or authenticated self or service scope where there is no module. Teachers must also be the recipient or have explicitly delegated scope. Worker access is action-scoped. [Notifications OpenAPI](../../contracts/http/v1/notifications.openapi.json), [contract authorization rules](../../contracts/README.md) |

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

## Historical native Draw.io verification (R1-reported)

On December 2, 2026, R1 reported completing all six checks on the functional
diagram in revision `7954eb65415bcb91e097adcad878aecca12bfb63`, before the
Notifications REST connector was added. R1 also reported that the deployment
diagram passed the same six checks in the previous manual verification. Its
editable source and SVG are byte-for-byte unchanged in the R5 correction.

1. The diagrams opened without errors.
2. Text and connectors were visible.
3. Individual components were editable.
4. Native SVG export worked.
5. Native PNG export worked at 200%.
6. Native exports matched their source diagrams.

## R5 native Draw.io verification — 2026-12-02

R1 manually verified the corrected functional diagram in the working
tree based on integration commit
`a3b100177ee797ee20c3b25c0611fa02b3a842ee`.

- [x] Diagram opens without errors.
- [x] All labels and connectors are visible.
- [x] Individual components remain editable.
- [x] Native SVG export at 100% works.
- [x] Native PNG export at 200% works.
- [x] Both native exports match the revised source.

All six checks passed according to R1's manual verification.
The deployment diagram remains unchanged.

Native verification is complete for the current correction.

## Historical local validation

These results apply to the earlier feature revision before the R5 correction
and the integration of the newer `dev`.

| Check | Observed result |
| --- | --- |
| XML and source-to-SVG comparison | Passed. Both Draw.io sources and SVGs parsed with `xmllint`. Local assertions checked cell IDs, parent and connector references, connector geometry, labels, service and cloud boundaries, the four Kafka routes and their DLQs, and the Nova allocations against the S01-16 plan. |
| Preview render and inspection | Both local PNGs were rendered from the paired SVGs with librsvg and Cairo at 2×. Inspection covered the full pages, connector labels, human review, the functional legend, and the deployment footer and margins. |
| `make validate` | Passed with the existing local Python tools and pinned Terraform. |
| `make test` | Passed with loopback access. The suite reported 578 tests total, with 525 passed, 53 opt-in skips and 0 failed. The sandboxed run could not create the Kafka fixture's loopback socket. |
| `make ci` | Locks, lint, secrets and tests passed with loopback and Docker access using the cached pinned lint images. The sandboxed run failed at lint and tests because it could not reach Docker or create the loopback socket. |
| Whitespace and evidence links | `git diff --check` and separate no-index checks for all five untracked deliverables passed. Evidence links resolve using the tracked tree plus the five deliverables. |
| Artifact and credential checks | All five proposed deliverables returned zero findings when scanned individually. The raw repository audit returned the same 61 existing findings with or without the five files. The CI credential check passed with the repository's existing allowlist. Both PNGs remain ignored and trigger the binary artifact policy when scanned directly. |

## R5 local validation — 2026-12-02

These checks cover the R5 working-tree corrections on integration commit
`a3b100177ee797ee20c3b25c0611fa02b3a842ee`.

| Check | Observed result |
| --- | --- |
| XML and source-to-SVG comparison | Passed. Both diagrams parsed with `xmllint`. Labels, boxes, connector routes and arrow directions matched the SVGs. The new REST read matched the Notifications contract. All four Kafka topics and all four DLQs were unchanged and matched the catalogue. The deployment source and SVG were byte-for-byte unchanged. |
| Functional render | Passed full-page and connector inspection for clipping, overlaps and clear crossing gaps. The ignored `apps/web/architecture/functional.png` is a 3328 × 2360 librsvg/Cairo preview of the paired SVG. Subsequent native Draw.io verification passed all six R1-reported checks. |
| `make validate` | Passed using the existing local Python environment and Terraform executable. |
| `make test` | Passed with loopback access. 611 total, 558 passed, 53 skipped, 0 failed. |
| `make ci` | Passed the locks, lint, secrets and tests gates with loopback and Docker access. |
| Whitespace and evidence links | `git diff --check` passed and local evidence links resolved. |
| Artifact and credential checks | The five S01-17 deliverables returned zero audit findings. The raw repository audit reported 61 findings outside those files. The CI credential gate passed with the existing allowlist. Both PNGs are ignored and untracked. |

## Acceptance status

Final acceptance remains pending S01-16 dependency confirmation,
independent peer review and hosted CI for the corrected revision.
R1's fresh native functional verification is complete. The
diagrams describe planned architecture. Runtime deployment verification
remains pending.
