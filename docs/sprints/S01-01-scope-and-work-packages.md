# S01-01 — Scope and individual work packages

Status: DRAFT — PENDING ACCEPTANCE AND PEER REVIEW.
Owner: R1 — Abderrahman (Chaoui), GitHub `ChAoUiv04sh`.
Canonical issue: [S01-01, GitHub issue #1](https://github.com/nine11-tech/CIRRUS/issues/1).
Sprint: 1. Priority: P0. Estimate: 2 points. Support roles: none. Dependencies: none.
Draft base revision: `940a7ac03cdb316354e6f36dd55bc671b1226694`.

## 1. Purpose and scope

CIRRUS aims to identify attendance from a teacher-uploaded classroom photo, compare recognition results with the official roster, and produce a human-reviewed P/A export on OpenStack DevStack. The [official requirements](../source/requirements.txt) and [requirements traceability](../source/traceability.md) define the project obligations; the [canonical roadmap](../../roadmap.html) and [backlog](backlog.json) define issue scope, ownership, acceptance criteria and dependencies.

The project includes five services (`auth`, `students`, `recognition`, `attendance`, `notifications`), a web interface, PostgreSQL, Swift, Kafka, cloud provisioning, security, observability and final demonstration evidence. These are planned project deliverables, not achievements established by this document.

S01-01 records the five individual work packages, a proposed meeting cadence, open questions and risks, and an illustrative local acceptance report. It does not implement application behavior, contracts, provisioning, group registration, the official calendar or integration-host booking. S01-15 and S01-18 retain those planning responsibilities. S01-02 depends on S01-01; this draft does not establish that its prerequisite is complete.

The existing [architecture overview](../architecture/overview.md), [foundation ADR](../decisions/0001-foundation.md), [local cloud ADR](../decisions/0002-local-cloud.md), [engineering instructions](../../AGENTS.md) and [contribution rules](../../CONTRIBUTING.md) govern the work:

- Keystone owns identity and authorization. Service-owned PostgreSQL schemas/roles must not receive direct cross-service writes. Swift stores photos; PostgreSQL stores structured data and object references.
- REST contracts and versioned Kafka envelopes define service communication. Events carry object references and correlation IDs, never image bytes or embeddings.
- Each developer tests owned issues independently with synthetic fixtures and local adapters. Integration checkpoints and final deployment use one designated powerful PC. No compatibility or deployment success is assumed.
- Use portable paths, environment templates, immutable dependency locks and images verified on the target CPUs. The exact cloud/model locks remain owned backlog work.
- Follow [privacy requirements](../security/privacy.md): authorized use, data minimization and human review before attendance finalization. Keep credentials, student photographs, embeddings, model weights and Terraform state out of Git.
- Work branches start from verified `dev`; reviewed work targets `dev`. The contribution rules require peer review and actual evidence. Local issue evidence and the [final reproduction gate](../operations/reproduction.md) are separate.

## 2. Five individual work packages

The role descriptions come from the canonical roadmap. Names and GitHub accounts are recorded in the [sprint guide](README.md) and [publisher mappings](../../scripts/issues/publish.py). The examples below summarize existing assignments; they do not replace the complete backlog or add dependency edges. Each issue keeps its recorded primary owner and support roles.

CONFIRMED — All five CIRRUS team members unanimously agreed to their assigned R1–R5 responsibilities during an actual team meeting.

Evidence: direct report from the team coordinator. Meeting minutes and individual approval links: NOT PROVIDED. This reported team agreement confirms the responsibility assignments; detailed handoffs remain PENDING CONFIRMATION, and no individual handoff approvals have been reported. Acceptance and peer review of this draft remain pending.

### R1 — Abderrahman — Product, Frontend & Coordination

Recorded owner: Abderrahman (Chaoui), GitHub `ChAoUiv04sh`.

- Responsibility boundaries: teacher interface, upload/review/export journeys, demo fixtures and coordination. Recorded repository areas include `apps/web/` and `tests/e2e/`; planning documentation is addressed in section 7.
- Major expected deliverables: this scope record (S01-01), teacher/admin storyboard (S01-12), group/calendar record (S01-15), integration-host planning (S01-18), acceptance runner (S04-07), and final acceptance coordination (S04-18).
- Documented handoffs: R3 owns S01-02 with R1/R4 support and a dependency on S01-01. R3/R4 support R1's S01-12. R2/R5 support R1's S01-18. All four other roles support S04-07 and S04-18; those issues retain their own criteria and dependencies.
- Responsibility assignment: CONFIRMED by the reported unanimous team agreement. Detailed handoffs: PENDING CONFIRMATION; no specific handoff approval reported.

### R2 — Khalid — DevStack, OpenStack & Terraform

Recorded owner: Khalid, GitHub `khalidfaqir`.

- Responsibility boundaries: cloud provisioning specifications, infrastructure and cloud probes, with operations documentation. ADR 0002 assigns Terraform project networks, security groups, Swift containers and Heat stack invocation; Heat owns guest compute topology, and Kubernetes owns application workloads.
- Major expected deliverables: host readiness probe (S01-05), Swift adapter/Terraform contract (S01-10), cloud architecture mapping (S01-16), real DevStack and Terraform integration (S02-17/S02-18), and Heat/Kubernetes on Nova guests (S03-20).
- Documented handoffs: R5 supports S01-05, S02-17/S02-18 and S03-20; R3 supports S01-10. S01-16 depends on S01-05 and R3's S01-08, with R3/R5 support. R1 owns the S01-18 host plan, with R2/R5 support; the physical PC owner is still TBD.
- Responsibility assignment: CONFIRMED by the reported unanimous team agreement. Detailed handoffs: PENDING CONFIRMATION; no specific handoff approval reported.

### R3 — Hamza — Backend, PostgreSQL & Attendance

Recorded owner: Hamza, GitHub `mizolah123`.

- Responsibility boundaries: `services/auth/`, `services/students/`, `services/attendance/` and database migrations; business rules, roster consistency, reviewed export and audit. Auth integrates Keystone under the existing architecture.
- Major expected deliverables: P/A business rules (S01-02), REST/Kafka contracts (S01-08), PostgreSQL schemas/migrations, backend service behavior and tests, and the API/operations handbook (S04-11).
- Documented handoffs: S01-02 depends on R1's S01-01 and has R1/R4 support. S01-08 depends on S01-02 and has R5/R4 support. R3 supports R2's S01-10 and R4's full-flow checkpoint S03-24. R1/R5 support S04-11.
- Responsibility assignment: CONFIRMED by the reported unanimous team agreement. Detailed handoffs: PENDING CONFIRMATION; no specific handoff approval reported.

### R4 — Anass — Recognition, Evaluation & Privacy

Recorded owner: Anass, GitHub `nine11-tech`.

- Responsibility boundaries: `services/recognition/`, evaluation fixtures, CPU model feasibility and privacy review. This role does not replace institutional authorization or human attendance review.
- Major expected deliverables: privacy/threat-model work (S01-03), pinned model feasibility evidence (S01-04), recognition worker and evaluation results, and leadership of the real checkpoints S02-19 and S03-24.
- Documented handoffs: R2/R3 support S01-03. R4 supports R3's S01-02/S01-08 and R5's S01-06. S02-19 depends on S02-08, S02-12, S02-14 and S02-18, with R2/R5 support. S03-24 depends on S03-10, S03-13 and S03-21, with R5/R3 support.
- Responsibility assignment: CONFIRMED by the reported unanimous team agreement. Detailed handoffs: PENDING CONFIRMATION; no specific handoff approval reported.

### R5 — Ismail — Platform, Kafka, Automation & QA

Recorded owner: Ismail, GitHub `oubellaismail`.

- Responsibility boundaries: Kafka, notifications, event tests, CI, Kubernetes release workloads and automation. Recorded areas include `services/notifications/`, `infrastructure/kubernetes/` and CI workflows; R2 retains the cloud provisioning responsibilities above.
- Major expected deliverables: reproducibility/version locks (S01-06), Kubernetes release templates (S03-11), Kafka-lag autoscaling (S03-13), notification behavior (S03-15), real service deployment (S03-21), and release/rollback evidence (S04-01/S04-20).
- Documented handoffs: R2/R4 support S01-06 and R2 supports S03-11. S03-21 depends on S03-11, S03-18 and R2's S03-20, with R3 support. S04-20 depends on S04-01 and S03-21, with R2 support. These handoffs do not establish that any deployment has run.
- Responsibility assignment: CONFIRMED by the reported unanimous team agreement. Detailed handoffs: PENDING CONFIRMATION; no specific handoff approval reported.

## 3. Meeting cadence

The recurring schedule remains proposed. R1's meeting coordination and decision-log maintenance responsibilities are CONFIRMED, based on the team coordinator's direct report.

| Item | Arrangement and status |
| --- | --- |
| Frequency | Weekly — PROPOSED |
| Day | Sunday — PROPOSED |
| Time | 21:00–22:00 — PROPOSED |
| Timezone | Africa/Casablanca |
| Duration | 60 minutes — PROPOSED |
| Communication channel | TBD |
| Meeting coordinator | R1 — Abderrahman — CONFIRMED |
| Decision-log maintainer | R1 — Abderrahman — CONFIRMED |
| Schedule approval | PENDING TEAM APPROVAL |

The actual meeting confirming responsibilities does not establish approval of the recurring Sunday meeting schedule. No meeting date or attendance record has been provided.

Proposed agenda: review local evidence, handoffs, blockers and open log entries. This agenda is also pending team confirmation. Record the schedule agreement and its evidence before treating the cadence as approved.

## 4. Decision and risk log

The log preserves the original questions and risks, records confirmed decisions and tracks remaining OPEN items. Responsible issue owners remain as recorded in the backlog; R1's confirmed coordination/log duties use the coordinator's direct report. Proposed/TBD or Unassigned owners remain explicit. These IDs identify log entries, not new backlog issues.

| Unique ID | Question, decision or risk | Responsible owner | Status | Next action | Evidence/reference |
| --- | --- | --- | --- | --- | --- |
| S01-01-Q01 | Original question: will the team agree to the proposed cadence, coordinator, day/time and channel? R1 coordination and decision-log maintenance are now CONFIRMED; weekly schedule and communication channel remain OPEN. | R1 — confirmed coordinator and decision-log maintainer; recurring schedule/channel require team approval | OPEN — QUESTION (schedule/channel); R1 duties CONFIRMED | Obtain team approval of the proposed weekly Sunday 21:00–22:00 Africa/Casablanca schedule and agree on a channel; record the approval reference. | Section 3; coordinator's direct report confirms R1 duties; no recurring-schedule/channel approval reported |
| S01-01-Q02 | Original question: do the five contributors confirm this consolidated package summary and their handoffs? R1–R5 responsibility assignments are now unanimously CONFIRMED; detailed handoffs remain pending under S01-01-Q05. | Recorded package owners: R1, R2, R3, R4, R5; confirmed coordination/log maintenance: R1 | RESOLVED — responsibility agreement; handoff follow-up in S01-01-Q05 | Retain the reported responsibility agreement; follow up detailed handoffs separately without changing canonical assignments. | Section 2; coordinator's direct report of the actual team meeting; minutes/individual approval links NOT PROVIDED; [canonical backlog](backlog.json) |
| S01-01-R01 | Risk: the integration PC's controller, capacity, virtualization and availability are unconfirmed; integration may be blocked. | R1 owns S01-18, supported by R2/R5; physical PC owner and integration lead: TBD | OPEN — RISK | Resolve specs, ownership, per-guest budget with at least 15% headroom and bookings in S01-18 after S01-15. No host probing or booking is performed here. | [S01-18](../../roadmap.html#s01-18); [ADR 0002](../decisions/0002-local-cloud.md) |
| S01-01-Q03 | Question: what are the official sprint dates, defense date and group-registration acknowledgment? | R1, recorded S01-15 owner | OPEN — QUESTION | Obtain official confirmations and record calendar/submission evidence under S01-15. No dates or acknowledgment are invented here. | [S01-15](../../roadmap.html#s01-15); [brief](../source/requirements.txt) |
| S01-01-Q04 | Question: should the planning document remain under docs/sprints/ despite the generic apps/web/ and tests/e2e/ issue wording? | Proposed: R1 to coordinate; placement approval owner: TBD | OPEN — QUESTION | Confirm the proposed location and record the decision/reference before finalization; do not edit the issue in this draft. | Section 7; [GitHub issue #1](https://github.com/nine11-tech/CIRRUS/issues/1); [publisher deliverable mapping](../../scripts/issues/publish.py) |
| S01-01-Q05 | Question: have the detailed handoffs in each R1–R5 package been specifically agreed? No individual handoff approvals have been reported. | R1 coordinates follow-up and maintains the log; specific handoff approvers: Unassigned | OPEN — QUESTION | R1 to identify the appropriate approvers with the affected package owners, obtain specific handoff confirmations and record evidence. | Section 2; outstanding handoff portion of S01-01-Q02; no specific handoff agreement reported |

Existing architectural decisions remain in ADR 0001 and ADR 0002. This log does not approve frameworks, cloud versions, a physical host, resource measurements or a new architecture. Future resolution should cite the applicable ADR or owning issue and retain the history of the question and its evidence.

## 5. Sample local acceptance report

**ILLUSTRATIVE TEMPLATE — NOT RUN.** This section is a reusable example, not evidence of executed checks or team approval. All observed results and example evidence remain NOT RUN even if separate draft structure checks are later performed.

| Report field | Illustrative value |
| --- | --- |
| Issue ID | S01-01 |
| Report revision | TBD; record the exact reviewed revision and working-tree diff when used |
| Draft base revision | 940a7ac03cdb316354e6f36dd55bc671b1226694; this identifies the base, not a committed draft |
| Validation environment | NOT RUN — record actual OS, CPU architecture, tools and versions when executed |
| Fixture/input | NOT RUN — this Markdown draft and synthetic planning examples only; no personal or biometric dataset |
| Check/review procedure | NOT RUN — compare packages and owners with canonical sources, inspect cadence/approval evidence, and review the log; exercise the missing-field examples below in memory |
| Observed result | NOT RUN |
| Evidence reference | NOT RUN — add the actual sanitized review record, command/output reference and approval evidence when available |
| Overall status | NOT RUN — illustrative template; acceptance remains pending |
| Reviewer | TBD — no reviewer approval recorded |

The following are proposed review cases. Expected outcomes describe the intended review rule, not an observed success. A proposed cadence being recorded does not establish its approval.

| Case | Check or review procedure | Expected result | Observed result | Evidence reference |
| --- | --- | --- | --- | --- |
| EX-01 | Compare the five packages, names/accounts and responsibilities with the roadmap, backlog and publisher mappings. | Exactly R1–R5 are represented with recorded owners; no responsibility or issue ownership is silently reassigned. | NOT RUN | NOT RUN |
| EX-02 | Inspect section 3 for frequency, duration, day/time, channel, coordinator and approval status. | Proposed cadence is recorded and pending items are explicit. Final acceptance remains pending until team confirmation is evidenced. | NOT RUN | NOT RUN |
| EX-03 | Inspect each log entry for a unique ID, question/risk, responsible owner, status, next action and reference. | Required fields are present; Proposed/TBD owners remain visibly unresolved. Finalization requires confirmation of unresolved ownership. | NOT RUN | NOT RUN |
| EX-04 | Consider a synthetic package row with its recorded owner omitted; leave the actual draft unchanged. | Flag the missing owner and assess the first criterion as incomplete. | NOT RUN | NOT RUN |
| EX-05 | Consider a synthetic draft with the cadence omitted, or pending cadence represented as approved without evidence; leave the actual draft unchanged. | Flag the missing cadence or unsupported approval and assess the first criterion as incomplete. | NOT RUN | NOT RUN |
| EX-06 | Consider a synthetic question/risk with no responsible owner or Proposed/TBD marker; leave the actual draft unchanged. | Flag the ownerless entry and assess the second criterion as incomplete. | NOT RUN | NOT RUN |

When this template is actually used, record the review date, procedures, expected/observed results, evidence and reviewer. Keep unsupported outcomes NOT RUN. Do not infer application behavior, CI success, architecture compatibility or deployment acceptance from a documentation review.

## 6. Acceptance criteria assessment

The criteria below reproduce the live GitHub issue and canonical backlog unchanged. Neither criterion is DONE in this draft.

| Exact acceptance criterion | Proposed documentary evidence | Current assessment |
| --- | --- | --- |
| Five work packages, owners and meeting cadence are recorded | Sections 2 and 3; canonical role mappings and the coordinator's direct report confirm all five responsibility areas and R1 coordination/log maintenance | DRAFT — responsibility assignments and R1 duties CONFIRMED; recurring schedule PROPOSED; detailed handoff confirmation and acceptance verification pending |
| A decision log tracks open questions, risks and owners | Section 4, preserving log history and tracking remaining open items with IDs, accountable or Proposed/TBD/Unassigned owners, next actions and source references | DRAFT — responsibility agreement RESOLVED; schedule/channel, handoffs, integration-PC risk, calendar/registration and placement remain OPEN; unresolved ownership confirmation and acceptance verification pending |

The description's additional deliverable, a sample local acceptance report, is provided in section 5 as an ILLUSTRATIVE TEMPLATE with every example NOT RUN. It is not an executed acceptance report. Actual review evidence and peer review remain outstanding under CONTRIBUTING.md.

## 7. Outstanding confirmations

Before this document is finalized, obtain evidence for:

- Specific agreement on detailed handoffs, with approvers and evidence recorded under S01-01-Q05. The five responsibility assignments are already CONFIRMED by the reported unanimous team agreement.
- Team approval of the proposed weekly Sunday 21:00–22:00 Africa/Casablanca schedule (60 minutes).
- Agreement on the meeting communication channel, currently TBD. R1 coordination and decision-log maintenance are already CONFIRMED.
- Responsible ownership for remaining Proposed/TBD/Unassigned risk and decision duties, including unknown approvers, and a record of how open items will be followed up.
- Team/reviewer agreement on final documentation placement under S01-01-Q04.
- Actual acceptance review and evidence, plus selection of a peer reviewer and their approval. The illustrative report cannot serve as acceptance or peer approval.

Track official calendar/registration facts in S01-15 and integration-PC ownership, capacity, lead and bookings in S01-18. Their confirmations remain open in this log; finalizing S01-01 does not complete those issues or authorize their execution.

### Proposed planning-document placement

GitHub issue #1 includes the generic deliverable text: `apps/web/ and tests/e2e/ — Scope and individual work packages and test evidence`. The publisher applies those areas to R1 issues generally; S01-01's description and criteria concern planning, governance and a sample report. The proposed location is therefore `docs/sprints/`, beside the canonical backlog and sprint guide, with a link from that guide. This keeps planning evidence discoverable without creating unrelated application or test changes.

The user authorized this location for the documentation draft. Team/reviewer confirmation of its final placement and interpretation of the generic issue wording remains OPEN in S01-01-Q04. No GitHub issue text, acceptance checkbox, canonical backlog record or existing ADR is changed by this proposal.
