# S01-01 — Scope and individual work packages

Status: TEAM AGREEMENT RECORDED — Closure pending follow-up review and GitHub acceptance. Documentary verification and human acceptance remain separate evidence boundaries.
Owner: R1 — Abderrahman (Chaoui), GitHub `ChAoUiv04sh`.
Canonical issue: [S01-01, GitHub issue #1](https://github.com/nine11-tech/CIRRUS/issues/1).
Sprint: 1. Priority: P0. Estimate: 2 points. Support roles: none. Dependencies: none.
Draft base revision: `940a7ac03cdb316354e6f36dd55bc671b1226694`.

## 1. Purpose and scope

CIRRUS aims to identify attendance from a teacher-uploaded classroom photo, compare recognition results with the official roster, and produce a human-reviewed P/A export on OpenStack DevStack. The [official requirements](../source/requirements.txt) and [requirements traceability](../source/traceability.md) define the project obligations; the [canonical roadmap](../../roadmap.html) and [backlog](backlog.json) define issue scope, ownership, acceptance criteria and dependencies.

The project includes five services (`auth`, `students`, `recognition`, `attendance`, `notifications`), a web interface, PostgreSQL, Swift, Kafka, cloud provisioning, security, observability and final demonstration evidence. These are planned project deliverables, not achievements established by this document.

S01-01 records the five individual work packages, the confirmed meeting cadence, open questions and risks, and an illustrative local acceptance report. It does not implement application behavior, contracts, provisioning, group registration, the official calendar or integration-host booking. S01-15 and S01-18 retain those planning responsibilities. S01-02 retains its canonical dependency on S01-01. Section 7 records the agreement to close S01-01.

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

Evidence: direct report from the team coordinator. Meeting minutes and individual approval links: NOT PROVIDED. This evidence concerns the meeting that confirmed the responsibility assignments. Ismail separately confirmed the R5 handoffs. The remaining individual confirmations are tracked under S01-01-Q05. Section 6 records documentary verification.

### R1 — Abderrahman — Product, Frontend & Coordination

Recorded owner: Abderrahman (Chaoui), GitHub `ChAoUiv04sh`.

- Responsibility boundaries: teacher interface, upload/review/export journeys, demo fixtures and coordination. Recorded repository areas include `apps/web/` and `tests/e2e/`; planning documentation is addressed in section 7.
- Major expected deliverables: this scope record (S01-01), teacher/admin storyboard (S01-12), group/calendar record (S01-15), integration-host planning (S01-18), acceptance runner (S04-07), and final acceptance coordination (S04-18).
- Documented handoffs: R3 owns S01-02 with R1/R4 support and a dependency on S01-01. R3/R4 support R1's S01-12. R2/R5 support R1's S01-18. All four other roles support S04-07 and S04-18; those issues retain their own criteria and dependencies.
- Responsibility assignment: CONFIRMED by the reported unanimous team agreement. Detailed handoffs: PENDING CONFIRMATION under S01-01-Q05.

### R2 — Khalid — DevStack, OpenStack & Terraform

Recorded owner: Khalid, GitHub `khalidfaqir`.

- Responsibility boundaries: cloud provisioning specifications, infrastructure and cloud probes, with operations documentation. ADR 0002 assigns Terraform project networks, security groups, Swift containers and Heat stack invocation; Heat owns guest compute topology, and Kubernetes owns application workloads.
- Major expected deliverables: host readiness probe (S01-05), Swift adapter/Terraform contract (S01-10), cloud architecture mapping (S01-16), real DevStack and Terraform integration (S02-17/S02-18), and Heat/Kubernetes on Nova guests (S03-20).
- Documented handoffs: R5 supports S01-05, S02-17/S02-18 and S03-20; R3 supports S01-10. S01-16 depends on S01-05 and R3's S01-08, with R3/R5 support. R1 owns the S01-18 host plan, with R2/R5 support. Khalid owns the PC and VM and leads technical integration per R1's 2026-12-04 report. [S01-18 responsibilities](S01-18-integration-coordination.md#integration-host-and-responsibilities)
- Responsibility assignment: CONFIRMED by the reported unanimous team agreement. Detailed handoffs: PENDING CONFIRMATION under S01-01-Q05.

### R3 — Hamza — Backend, PostgreSQL & Attendance

Recorded owner: Hamza, GitHub `mizolah123`.

- Responsibility boundaries: `services/auth/`, `services/students/`, `services/attendance/` and database migrations; business rules, roster consistency, reviewed export and audit. Auth integrates Keystone under the existing architecture.
- Major expected deliverables: P/A business rules (S01-02), REST/Kafka contracts (S01-08), PostgreSQL schemas/migrations, backend service behavior and tests, and the API/operations handbook (S04-11).
- Documented handoffs: S01-02 depends on R1's S01-01 and has R1/R4 support. S01-08 depends on S01-02 and has R5/R4 support. R3 supports R2's S01-10 and R4's full-flow checkpoint S03-24. R1/R5 support S04-11.
- Responsibility assignment: CONFIRMED by the reported unanimous team agreement. Detailed handoffs: PENDING CONFIRMATION under S01-01-Q05.

### R4 — Anass — Recognition, Evaluation & Privacy

Recorded owner: Anass, GitHub `nine11-tech`.

- Responsibility boundaries: `services/recognition/`, evaluation fixtures, CPU model feasibility and privacy review. This role does not replace institutional authorization or human attendance review.
- Major expected deliverables: privacy/threat-model work (S01-03), pinned model feasibility evidence (S01-04), recognition worker and evaluation results, and leadership of the real checkpoints S02-19 and S03-24.
- Documented handoffs: R2/R3 support S01-03. R4 supports R3's S01-02/S01-08 and R5's S01-06. S02-19 depends on S02-08, S02-12, S02-14 and S02-18, with R2/R5 support. S03-24 depends on S03-10, S03-13 and S03-21, with R5/R3 support.
- Responsibility assignment: CONFIRMED by the reported unanimous team agreement. Detailed handoffs: PENDING CONFIRMATION under S01-01-Q05.

### R5 — Ismail — Platform, Kafka, Automation & QA

Recorded owner: Ismail, GitHub `oubellaismail`.

This package is a summary, not an exhaustive list of all 17 R5-owned issues. The [complete canonical backlog](backlog.json) retains the full scope, acceptance criteria, support roles and dependencies.

- Responsibility boundaries: Kafka, notifications, event tests, CI, Kubernetes release workloads and automation. Recorded areas include `services/notifications/`, `infrastructure/kubernetes/` and CI workflows; R2 retains the cloud provisioning responsibilities above.
- Major expected deliverables: reproducibility/version locks (S01-06); baseline CI with passing/invalid fixtures and rejection of failing tests, lint, secret findings and missing locks (S01-11); portable Compose role profiles with deterministic smoke output within the 8 GB development budget (S01-14); local Kafka broker/topics/schema tests validating schema versions and correlation IDs and rejecting invalid events (S02-11); synthetic storage → Kafka → recognition contract tests in which failed uploads never emit `photo.stored` (S02-14); retry, DLQ and idempotency tests preventing duplicate sessions/audit rows and tracing poison messages (S03-05); Kubernetes release templates (S03-11); Kafka-lag autoscaling (S03-13); notification behavior (S03-15); real service deployment (S03-21); and release/rollback evidence (S04-01/S04-20).
- Documented handoffs: R2/R4 support S01-06 and S01-11; R1/R3/R4 support S01-14. S01-11 and S01-14 have no recorded dependencies. S02-11 depends on R3's S01-08 and has no recorded support roles. S02-14 depends on S02-11, has R2/R4 support, and feeds R4's S02-19 checkpoint. S03-05 has R3/R4 support and no recorded dependencies; it feeds R3's S03-10 contract tests. R2 supports S03-11. S03-21 depends on S03-11, S03-18 and R2's S03-20, with R3 support. S04-20 depends on S04-01 and S03-21, with R2 support.
- Responsibility assignment: CONFIRMED by the reported unanimous team agreement. Detailed handoffs: CONFIRMED by [Ismail's November 22, 2026 handoff comment on PR #84](https://github.com/nine11-tech/CIRRUS/pull/84#issuecomment-7084078923).
- Informal S02-11 follow-up under S01-01-Q05: Ismail requested that R3 review the local Kafka topics and schema-version setup. He cited the existing S01-08 dependency for this informal review.

## 3. Meeting cadence

The recurring meeting arrangement is CONFIRMED by team agreement communicated through WhatsApp, as reported directly by R1. R1's previously confirmed meeting coordination and decision-log maintenance responsibilities are preserved.

| Item | Arrangement and status |
| --- | --- |
| Frequency | Weekly — CONFIRMED |
| Day | Sunday — CONFIRMED |
| Time | 21:00–22:00 — CONFIRMED |
| Timezone | Africa/Casablanca (Morocco time) — CONFIRMED |
| Duration | 60 minutes — CONFIRMED |
| Communication channel | Discord — CONFIRMED |
| Meeting coordinator | R1 — Abderrahman — CONFIRMED |
| Decision-log maintainer | R1 — Abderrahman — CONFIRMED |
| Schedule approval | CONFIRMED — reported team agreement through WhatsApp |

Evidence source: team agreement communicated through WhatsApp, as reported directly by R1. This is a reported agreement, not an independently inspected WhatsApp transcript. Message dates/timestamps, screenshots, meeting minutes, individual approval links and a Discord invitation URL have not been provided; none are inferred. The earlier actual meeting confirming responsibilities is separate from this recurring-schedule confirmation.

Proposed agenda: review local evidence, handoffs, blockers and open log entries. The agenda remains pending team confirmation; the recurring arrangement above is confirmed.

## 4. Decision and risk log

The log preserves the original questions and risks, records confirmed decisions and tracks remaining OPEN items. Responsible issue owners remain as recorded in the backlog; R1's confirmed coordination/log duties use the coordinator's direct report. Proposed/TBD or Unassigned owners remain explicit. These IDs identify log entries, not new backlog issues.

| Unique ID | Question, decision or risk | Responsible owner | Status | Next action | Evidence/reference |
| --- | --- | --- | --- | --- | --- |
| S01-01-Q01 | Original question: will the team agree to the proposed cadence, coordinator, day/time and channel? Final arrangement: weekly Sunday 21:00–22:00 Africa/Casablanca (60 minutes), on Discord, CONFIRMED. R1 coordination and decision-log maintenance remain CONFIRMED. | R1 — confirmed coordinator and decision-log maintainer | RESOLVED — recurring arrangement and R1 duties CONFIRMED | Retain the reported agreement and this original question; R1 coordinates meetings and maintains the log. | Section 3; team agreement through WhatsApp, reported directly by R1; no message dates, screenshots, minutes, individual approval links or invitation URL provided |
| S01-01-Q02 | Original question: do the five contributors confirm this consolidated package summary and their handoffs? R1–R5 responsibility assignments are now unanimously CONFIRMED. Ismail confirmed the R5 handoffs, and the remaining individual confirmations are tracked under S01-01-Q05. | Recorded package owners: R1, R2, R3, R4, R5; confirmed coordination/log maintenance: R1 | RESOLVED — responsibility agreement; handoff follow-up in S01-01-Q05 | Retain the reported responsibility agreement; follow up detailed handoffs separately without changing canonical assignments. | Section 2; coordinator's direct report of the actual team meeting; meeting minutes and individual assignment approval links NOT PROVIDED; [canonical backlog](backlog.json) |
| S01-01-R01 | Risk: integration may be blocked by insufficient physical backing storage. The historical Windows reading on 2026-12-04 was 106.46 GiB free. A subsequent reading was 113,270,718,464 bytes (105.49 GiB), with its observation date unconfirmed. R2 supplied a newer C: drive reading on 2026-12-06 of 110,555,688,960 bytes (102.96 GiB), leaving only 2.96 GiB above the 100 GiB minimum then in force; exact capture time was not provided. The latest reading, reported on 2026-12-18, is 81,907,732,480 bytes (about 76.3 GiB) free on C:. On 2026-12-20 R1 approved replacing the continuous 100 GiB minimum with a check before each heavy operation: physical free bytes must cover the operation's estimated growth plus a 20 GiB reserve and rollback headroom, and read-only work is exempt. No reading alone establishes deployment or snapshot safety, and the host is not declared ready: HTTPS setup and the VMware crash review remain open. Total physical capacity and the VM and snapshot backing details are pending. R1 reports that on 2026-12-04 the team approved the host, Khalid as PC/VM owner and technical lead, R1 for coordination and acceptance, the resource budget and backup strategy. R2 verified nested KVM. | R1 owns S01-18, supported by R2/R5. Khalid (R2) owns the PC/VM and the per-operation storage check. | OPEN — RISK (per-operation storage check required; VMware crash review open) | Before each heavy operation, apply the [S01-18 storage capacity rule](S01-18-integration-coordination.md#storage-capacity-rule) and record the reading, estimate, reserve, rollback headroom and decision in its run evidence. Confirm physical backing details. Report the VMware crash review before the live run. | [S01-18](../../roadmap.html#s01-18) · [Integration coordination record](S01-18-integration-coordination.md) · [ADR 0002](../decisions/0002-local-cloud.md) · [R1 capacity approval](https://github.com/nine11-tech/CIRRUS/issues/37#issuecomment-7885010242) |
| S01-01-Q03 | Question: what are the official sprint dates, defense date and group-registration acknowledgment? R1 confirms submission of the Groupe 5 list and reports professor acknowledgment through approval of the spreadsheet listing all five members. R1 confirms that on 2026-12-04 the team approved these flexible sprint start and end dates and the revised integration calendar. S01 runs from 2026-11-16 to 2026-12-04, S02 from 2026-12-05 to 2026-12-20, S03 from 2026-12-21 to 2027-01-03, and S04 from 2027-01-04 to 2027-01-10. Final preparation runs from 2027-01-11 to 2027-01-14. The confirmed Cloud TP exam is 2026-12-11 and the official soutenance is 2027-01-15. Implementation and integration may finish earlier as prerequisites are met. | R1, recorded S01-15 owner | RESOLVED — approved sprint boundaries, soutenance date and registration acknowledgment recorded | Use the approved dates for planning and the S01-18 calendar for integration bookings. | [S01-15](../../roadmap.html#s01-15) · [Official brief](../source/requirements.txt) · [Registration and calendar evidence](S01-15-registration-and-calendar.md) · [Approved integration calendar](S01-18-integration-coordination.md#integration-calendar) |
| S01-01-Q04 | Original question: should the planning document remain under docs/sprints/ despite the generic apps/web/ and tests/e2e/ issue wording? Decision: retain it under docs/sprints/. | R1 coordinates and records the team decision | RESOLVED — placement confirmed by R2, R3, R4 and R5 | Keep the sprint guide link and placement rationale in section 7. | Section 7 and peer replies supplied by R1. [GitHub issue #1](https://github.com/nine11-tech/CIRRUS/issues/1), [publisher deliverable mapping](../../scripts/issues/publish.py) |
| S01-01-Q05 | Original question: have the detailed handoffs in each R1–R5 package been specifically agreed? R5 confirmed the handoffs in section 2. The team agreed to close S01-01 and carry forward the remaining individual confirmations under this entry. | R1 coordinates follow-up and maintains the log. Remaining handoff approvers: Unassigned | OPEN — QUESTION | Identify remaining approvers with the affected package owners and record their confirmations. Track R5's requested informal R3 review of S02-11 Kafka topics and schema versions. | Sections 2 and 7 and peer replies supplied by R1. [Earlier conditional R5 review](https://github.com/nine11-tech/CIRRUS/pull/84#pullrequestreview-6013502001), [November 22 R5 handoff confirmation](https://github.com/nine11-tech/CIRRUS/pull/84#issuecomment-7084078923) |
| S01-01-Q06 | Question: when will the course announce the exact soutenance date? R1 confirmed on 2026-12-04 that the official date is 2027-01-15, superseding TBA. The team’s approved revision moves the S04 integration checkpoint from 2027-01-31 to 2027-01-10. | R1 | RESOLVED — official soutenance date recorded | Use the approved S04 checkpoint on 2027-01-10 and final preparation window on 2027-01-11 through 2027-01-14. | R1-reported course date and team calendar approval (2026-12-04) · [Academic calendar](S01-15-registration-and-calendar.md#academic-calendar) · [Integration calendar](S01-18-integration-coordination.md#integration-calendar) |
| S01-01-Q07 | Question: can an independently supervised, AI-assisted Codex clean-room rehearsal verify S02-15 AC2? R1 confirms that the team collectively approved this alternative on 2026-12-05. The independent supervision it required was never demonstrated. | R1, S02-15 owner and decision-log maintainer | RESOLVED for Sprint 2 by documented deviation | Retain the original AC2 criterion and cite the deviation with its evidence limits. Hamza's run was Codex-assisted, no independent human supervision was recorded, and the original “without help” wording was not literally passed. | [Abderrahman (ChAoUiv04sh), S02-15 owner, accepted the deviation on 2026-12-11](https://github.com/nine11-tech/CIRRUS/issues/33#issuecomment-7632905630) · [Anass (nine11-tech) confirmed it for the team on 2026-12-13](https://github.com/nine11-tech/CIRRUS/issues/33#issuecomment-7679651745) · [S02-15 scope review record](../../tests/e2e/S02-15-onboarding.md#ac2-scope-decision-for-independent-review) |

Existing architectural decisions remain in ADR 0001 and ADR 0002. The S01-18 record captures the reported host and budget approval and links the measured host-readiness evidence. Future resolution should cite the applicable ADR or owning issue and retain the history of the question and its evidence.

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

The two exact criteria below are unchanged from the canonical backlog and roadmap. Historical reported outcomes and newly reproducible mechanical checks have separate evidence. Neither establishes institutional authorization, final document acceptance or peer approval; GitHub holds current publication and review facts.

| Exact acceptance criterion | Documentary evidence | Current assessment |
| --- | --- | --- |
| Five work packages, owners and meeting cadence are recorded | Sections 2 and 3; canonical role mappings and explicitly attributed team reports | Historical reported PASS; maintained A01/A03 and N01–N04 provide separate reproducible evidence in section 6.2. R5 handoffs are confirmed and the remaining confirmations stay open under Q05 |
| A decision log tracks open questions, risks and owners | Section 4; unique IDs, questions/risks, explicit owners or qualified unknowns, statuses, next actions and references | Historical reported PASS; maintained A02/A03 and N05–N07 provide separate reproducible evidence in section 6.2; tracking does not resolve unknown ownership |

Section 5 is an ILLUSTRATIVE TEMPLATE, not an executed acceptance report. Its six examples remain NOT RUN. The maintained checker verifies that distinction and preserves the sample byte-for-byte.

### 6.1 Historical reported verification

The original Step 13 record reported six positive and seven negative checks as executed. The original checker source and execution transcript were not retained. Its execution cannot be independently replayed. This does not establish that the original results were false. The following record preserves the historical procedure, observations and reported outcomes; it is not evidence of a new execution or a claim that the maintained checker is the original source.

| Execution field | Actual record |
| --- | --- |
| Verification date | 2026-11-21T13:17:35+00:00, Africa/Casablanca; actual local assessment timestamp, not a team-message or meeting timestamp |
| Verification environment | Repository root; Linux 7.2.15+kali-amd64, x86_64; Python 3.14.8, standard library only; no installations or network operations |
| Reviewed revision | HEAD `ee660c14139c1f1669185f1076354ffb02f9c65a` plus the uncommitted Step 13 diff to this file; branch `docs/S01-01-scope-work-packages` |
| Assessed-content SHA-256 | `c4f23a5f665e9961a8feeb70e67c8a867babb16a9d19c60e35a0d8e16afe2249` |
| Digest definition | UTF-8 document with the entire section 6.1 excluded, from its preceding newline through the newline before section 7; this avoids a self-referential digest and identifies the assessed content, including the unchanged sample |
| Inputs | This Markdown document; `roadmap.html` embedded issue data; `docs/sprints/backlog.json`; literal `OWNERS` mapping in `scripts/issues/publish.py`; original document read with `git show HEAD:docs/sprints/S01-01-scope-and-work-packages.md` |
| Procedure/command evidence | Originally cited Step 13 session transcript (not retained): a one-shot `python3 -B -` standard-library checker reading these inputs, parsing sections/tables, asserting the checks below and printing PASS lines A01–A06/N01–N07; no checker file or modified fixture was written |
| Mutation isolation | Seven independent copies of the document or parsed log were altered only in memory; each expected rejection was observed; the actual file was not used as a failure fixture |
| Executor/reviewer | Codex executed the local checks; peer reviewer not selected and peer approval NOT RUN |

The historical record describes a checker that compares the entire backlog with the roadmap's embedded JSON, reads the publisher's owner mapping with `ast.literal_eval` without executing the publisher, and parses the numbered Markdown sections. For AC1 it compares the five package IDs and recorded names/accounts with that mapping, checks each responsibility confirmation, and requires every confirmed cadence field plus the reported evidence source. For AC2 it parses six-column log rows, requires unique IDs and nonempty fields, checks responsible roles or explicit unknown-owner markers, and verifies the expected OPEN/RESOLVED split. The record attributed the evidence references below to session output; those output lines are not retained as independently reviewable evidence.

| Evidence reference | Verification procedure | Expected result | Historically reported observation | Historical result |
| --- | --- | --- | --- | --- |
| A01 — AC1 | Compare section 2 with canonical owner mappings; inspect section 3's frequency, day, time, timezone, duration, channel, R1 duties and reported evidence. | Exactly five correctly owned, confirmed packages; complete confirmed cadence; accurate report provenance. | R1 Abderrahman/ChAoUiv04sh, R2 Khalid/khalidfaqir, R3 Hamza/mizolah123, R4 Anass/nine11-tech, R5 Ismail/oubellaismail; all responsibilities confirmed; weekly Sunday 21:00–22:00 Africa/Casablanca, 60 minutes, Discord confirmed; R1 duties confirmed; coordinator's responsibility report and R1's reported WhatsApp agreement distinguished. | REPORTED PASS — NOT INDEPENDENTLY REPLAYABLE |
| A02 — AC2 | Parse section 4; check IDs, six nonempty fields, questions/risk, status and responsible owner/unknown markers. | Questions and risks tracked with unique IDs, statuses and explicit responsible or unknown owners. | Six unique entries; Q01/Q02 RESOLVED; R01/Q03/Q04/Q05 OPEN; responsible roles present; physical PC/integration lead and placement approver TBD, specific handoff approvers Unassigned. | REPORTED PASS — NOT INDEPENDENTLY REPLAYABLE |
| A03 — exact criteria | Compare section 6 criterion text with canonical S01-01 acceptance strings; compare backlog with roadmap JSON. | Both exact criteria preserved and canonical sources agree. | Both strings match exactly; backlog equals canonical roadmap data. | REPORTED PASS — NOT INDEPENDENTLY REPLAYABLE |
| A04 — sample preservation | Compare section 5 byte-for-byte with HEAD; count EX-01–EX-06 and inspect observed/evidence cells. | Sample exists and all six illustrative examples remain NOT RUN. | Section 5 unchanged; six cases, each with NOT RUN observed result and evidence. | REPORTED PASS — NOT INDEPENDENTLY REPLAYABLE |
| A05 — references | Compare the link list with HEAD; resolve local targets and HTML fragments; compare all Sxx-xx references with canonical IDs. | Existing links preserved; local targets/fragments and canonical IDs valid. | 19 local link occurrences/anchors resolve; 31 distinct canonical IDs valid; original link list unchanged. | REPORTED PASS — NOT INDEPENDENTLY REPLAYABLE |
| A06 — history/scope | Compare five package bodies, Q02/R01/Q03/Q04/Q05 rows and placement rationale with HEAD. Inspect the complete diff for boundaries and unsupported evidence. | Confirmed responsibilities, detailed handoffs, existing risk/questions and architecture preserved; only authorized documentation changes. | Package bodies, five preserved rows and placement rationale unchanged; Q01 retains its original question with the new resolution; architecture/backlog/ADRs untouched; no fabricated message metadata or approval artifacts. | REPORTED PASS — NOT INDEPENDENTLY REPLAYABLE |
| N01 — missing role | Remove the entire R5 package from an in-memory document copy, then rerun AC1. | AC1 rejects missing role. | Role-set check rejected the four-package copy. | REPORTED PASS — NOT INDEPENDENTLY REPLAYABLE |
| N02 — missing package owner | Replace only R5's recorded owner line in a fresh copy, then rerun AC1. | AC1 rejects missing owner. | Canonical owner check rejected the copy. | REPORTED PASS — NOT INDEPENDENTLY REPLAYABLE |
| N03 — missing cadence | Remove section 3's cadence content in a fresh copy, then rerun AC1. | AC1 rejects missing cadence. | Cadence-field check rejected the copy. | REPORTED PASS — NOT INDEPENDENTLY REPLAYABLE |
| N04 — unsupported confirmation | Remove the reported WhatsApp evidence phrase in a fresh copy while keeping confirmed cadence fields. | AC1 rejects unsupported approval. | Cadence-evidence check rejected the copy. | REPORTED PASS — NOT INDEPENDENTLY REPLAYABLE |
| N05 — empty log owner | Empty Q01's owner field in an in-memory parsed-log copy, then rerun AC2. | AC2 rejects empty owner field. | Required-field check rejected the copy. | REPORTED PASS — NOT INDEPENDENTLY REPLAYABLE |
| N06 — unmarked unknown owner | Replace Q01's owner with `unknown` in a fresh copy without a role or Proposed/TBD/Unassigned marker. | AC2 rejects an owner without a responsible role or explicit permitted unknown marker. | Owner-marker check rejected the copy. | REPORTED PASS — NOT INDEPENDENTLY REPLAYABLE |
| N07 — duplicate log ID | Give Q02 the same ID as Q01 in a fresh parsed-log copy, then rerun AC2. | AC2 rejects duplicate IDs. | Unique-ID check rejected the copy. | REPORTED PASS — NOT INDEPENDENTLY REPLAYABLE |
| V01 — whitespace | Run `git diff --check`. | Exit 0 with no whitespace errors. | Exit 0; no output. | REPORTED PASS — NOT INDEPENDENTLY REPLAYABLE |
| V02 — repository validator | Inspect and run `python3 -B scripts/checks/validate.py`. | Exit 0; roadmap fidelity, dependencies, Markdown links, shell syntax and safe environment defaults pass. | Exit 0; printed `PASS: roadmap fidelity, dependencies, Markdown links, shell syntax, environment defaults`. | REPORTED PASS — NOT INDEPENDENTLY REPLAYABLE |
| L01 — external evidence limits | Independently inspect WhatsApp messages, Discord access and external link reachability. | Independently corroborated agreement/access, if performed. | NOT RUN — no message artifacts/invitation supplied and no network checks in this local assessment; existing external links preserved. | NOT RUN |
| L02 — peer review | Obtain an independent peer's review and approval. | Recorded peer approval. | NOT RUN — reviewer selection and approval remain outstanding; no review request made. | NOT RUN |

The historical record's six positive and seven negative PASS claims are retained above as reported outcomes only. Its stated content digest identifies the historical assessed content with section 6.1 excluded; it is not an execution attestation or a digest of this revised document.

### 6.2 New reproducible verification

The [maintained verifier](../../scripts/checks/verify_s01_01_acceptance.py) and [synthetic tests](../../tests/test_s01_01_acceptance.py) are NEW repository-owned verification, reconstructed from the documented behavior. They do not replay Step 13 or recover its missing source. They use Python 3.12+ standard library and Git; no installation, network access, publisher execution or Git modification is required.

The verifier always reads the CURRENT working-tree report, including local edits. Its output identifies the actual report and input SHA-256 digests, verifier source digest and resolved reference versions. It does not require the report to match an old committed digest. Paths are repository-relative; `--repo PATH` selects another repository root without relying on a personal path.

From the repository root:

```sh
python3 -B scripts/checks/verify_s01_01_acceptance.py --historical-ref ee660c14139c1f1669185f1076354ffb02f9c65a
python3 -B -m unittest discover -s tests -p test_s01_01_acceptance.py -v
python3 -B scripts/checks/validate.py
python3 -B scripts/checks/audit_clean_clone.py --include-untracked
git diff --check
```

For this correction's three-file write restriction, do not run the existing `make validate` recipe: its `lint` prerequisite uses `compileall`, which explicitly writes bytecode even with bytecode imports disabled. Run `python3 -B scripts/checks/validate.py` and compile Python sources in memory with the built-in `compile` function instead. The full `make test` suite also creates temporary directories and files outside the allowed paths; record it as NOT RUN under this restriction. The targeted S01-01 suite uses only in-memory fixtures and adapters. Normal unrestricted contribution checks remain governed by CONTRIBUTING.md.

`--historical-ref` retains the fixed default above for A04's section 5 sample and A05's link-preservation baseline. A checkout must contain that commit object; shallow or incomplete history may lack it. The utility never fetches it. Missing references are ERROR, not skipped checks. The former A06 scope baseline and shared-file snapshot comparisons are retired: valid log additions/updates, package-summary growth and ordinary shared-file maintenance are allowed. A02 still rejects malformed log records, A03 still compares current canonical data, and A05 still validates current linked resources.

Verifier exits: 0 means all five mechanical checks A01–A05 passed; 1 means a completed verification found documentary failures; 2 means an input could not be read or parsed and verification is incomplete. Output reasons identify the failed context. Human evidence is outside automated PASS. Results are deterministic for unchanged inputs and references; JSON key ordering is stable and no timestamp is generated by the verifier.

| Case | Maintained production logic | Scope of the new check |
| --- | --- | --- |
| A01 | `check_a01` | Parse exactly five packages and their canonical owners; parse required cadence fields; require reported provenance and explicit authenticity limits; reject recognized unsupported proof claims |
| A02 | `check_a02` | Parse the six-column log; require populated fields, unique IDs, roles or qualified unknowns, and consistent question/risk status categories; OPEN questions are allowed |
| A03 | `check_a03` | Compare exact report criteria with backlog/roadmap and check owner, sprint, priority, estimate, support and dependency metadata |
| A04 | `check_a04` | Compare section 5 with the historical baseline and require EX-01–EX-06 observed/evidence cells to remain NOT RUN |
| A05 | `check_a05` | Preserve historical link-target multiplicity while allowing valid additions; check relative targets, ATX Markdown/explicit HTML anchors and canonical roadmap IDs; external URLs are not contacted |

Every negative test starts with a fresh valid synthetic in-memory document and invokes the same `verify`/check functions used by the CLI. It asserts the specific rejection reason; no real agreement, credential, photo, embedding or external service is used.

| Case | Executable test | Required observed rejection |
| --- | --- | --- |
| N01 | `test_N01_missing_role` | `packages:expected_R1_through_R5_once` |
| N02 | `test_N02_missing_package_owner` | `package_owner:R5` |
| N03 | `test_N03_missing_cadence` | `cadence:required_fields` |
| N04 | `test_N04_missing_reported_attribution` | `cadence:reported_evidence_attribution` |
| N05 | `test_N05_empty_log_owner` | `log:empty_owner:S01-01-Q01` |
| N06 | `test_N06_unqualified_unknown` | `log:unqualified_owner:S01-01-Q01` |
| N07 | `test_N07_duplicate_log_id` | `log:duplicate_id` |

Previous-revision execution record: the following original paragraph belongs to verifier revision `20bcdfacb3d7bc33469f4296538c492a7b5d51ea`, before A06 retirement. Its reference to the command "above" means that revision's command, which also supplied `--scope-ref 8f955af5d34a68ad5e7a06f64de9144dab56d642`. Its six-check result and 39-test count are preserved history, not results for the revised verifier.

New observed execution: 2026-11-22T15:35:22Z (UTC), Linux x86_64, Python 3.14.8. The explicit-reference verifier command above returned exit 0: A01 PASS, A02 PASS, A03 PASS, A04 PASS, A05 PASS and A06 PASS within their mechanical scope. The S01-01 unittest command returned exit 0: 39 tests passed, including N01 PASS, N02 PASS, N03 PASS, N04 PASS, N05 PASS, N06 PASS and N07 PASS, each observing its specific rejection reason. The other 32 methods include the valid-document control, malformed inputs, reference failures, boundary changes, safe AST parsing, working-tree input selection and deterministic output. These are actual new outcomes, not historical Step 13 execution. Document and input digests are printed by the verifier; the evaluated document digest belongs in the execution output rather than inside this self-changing document.

Reported historical GitHub Actions evidence for the previous revision: the push and pull-request jobs each completed 85 tests successfully, including 39 S01-01 tests. The supplied historical run references are [run 45039983621](https://github.com/nine11-tech/CIRRUS/actions/runs/45039983621) and [run 45039987111](https://github.com/nine11-tech/CIRRUS/actions/runs/45039987111). These results were obtained before the current uncommitted A06 correction and do not validate the revised verifier or local patch. The results and references were supplied in the documentation-correction request; the run pages were not independently retrieved during this correction.

Current correction verification, recorded 2026-11-22T17:47:25Z (UTC): Linux x86_64, Python 3.14.8; branch `docs/S01-01-scope-work-packages`, HEAD `20bcdfacb3d7bc33469f4296538c492a7b5d51ea` plus the uncommitted correction to the three authorized files. Verifier source SHA-256: `472c95dc138273beb46fe60d7021bb9b5f1c730dc8ac8c76f02423712af73320`; test source SHA-256: `dd09f56318365a06c264b0440faca86e7c52b4c7a501921a075639eb4d81501f`. These identify the executed code, not a new commit. Python commands used `-B` and `PYTHONDONTWRITEBYTECODE=1` to prevent import bytecode writes.

| Command/check | Exit code | Observed result |
| --- | --- | --- |
| `python3 -B scripts/checks/verify_s01_01_acceptance.py --historical-ref ee660c14139c1f1669185f1076354ffb02f9c65a` | 0 | PASS: exactly A01–A05; current-input/report/source digests printed; only the historical report reference remains |
| `python3 -B -m unittest discover -s tests -p test_s01_01_acceptance.py -v` | 0 | 49 tests passed, including N01–N07, valid question/risk growth, ownership/status updates, qualified unknown owners, package-summary growth, loader/shared-file maintenance and malformed-log rejection |
| `python3 -B scripts/checks/validate.py` | 0 | PASS: roadmap fidelity, dependencies, Markdown links, shell syntax, environment defaults |
| In-memory Python syntax check, `python3 -B -` | 0 | Compiled all 9 Python sources under `scripts/` and `tests/` with built-in `compile`, without writing bytecode; also confirmed A01–A05 source bodies, section 5 and section 6.1 are unchanged from HEAD |
| `python3 -B scripts/checks/audit_clean_clone.py --include-untracked` | 0 | PASS: 49 tracked entries, 0 selected untracked entries, 11 HEAD-history commits, 69 unique blobs, no findings |
| `git diff --check` | 0 | No output; no whitespace errors |
| `make validate` | NOT RUN | Existing `compileall` recipe writes outside the three-file allowlist; direct validator and in-memory syntax checks above ran instead |
| `make test` | NOT RUN | Existing foundation/audit tests create temporary files outside the allowlist; the 49-test S01-01 suite ran instead |
| GitHub Actions CI for the current local patch | NOT RUN | The updated complete test suite and GitHub CI have NOT RUN for the local patch; the historical 85-test jobs above apply only to the previous revision |

The read-only syntax procedure was:

```sh
python3 -B - <<'PY'
from pathlib import Path
paths = sorted(p for folder in ('scripts', 'tests') for p in Path(folder).rglob('*.py'))
for path in paths:
    compile(path.read_bytes(), str(path), 'exec')
print('PASS:', len(paths), 'Python sources compiled in memory')
PY
```

Filesystem inventory checks included existing ignored bytecode caches and found changes only in the three authorized files; no extra files were created. This is local documentary verification, not execution of the full repository suite or CI. No new CI, peer approval, application/deployment acceptance, commit or GitHub action is claimed. Document digests belong in verifier output rather than this self-changing report; rerun the standalone verifier after recording evidence edits.

### 6.3 Human verification boundaries

Automation verifies structure, attribution and selected preservation properties. It cannot independently authenticate real team agreements, WhatsApp messages, institutional authorization, the truth of historical reports or peer approval. Recognized wording checks are bounded safeguards, not general semantic proof that every assertion is supported. Free-text scope changes require human review; the verifier is not a general security or authorization audit. A02 accepts OPEN risks and OPEN or RESOLVED questions. A01 checks each role's recorded handoff status and requires a linked source for a confirmed handoff.

Section 4 records the resolved Q04 placement decision and the remaining Q05 handoffs. Other Proposed/TBD/Unassigned duties remain open. The proposed agenda remains unapproved. Calendar/registration belongs to S01-15 and integration-host confirmation to S01-18. None is completed by documentary checks. An independent human review remains necessary; current review, CI and merge facts belong in GitHub rather than this durable report.

## 7. Outstanding confirmations

The team agreed to close S01-01 and carry the remaining individual handoff confirmations forward under Q05. Submit this documentation follow-up for independent peer review before recording closure in GitHub issue #1. The earlier scope document was merged in [PR #84](https://github.com/nine11-tech/CIRRUS/pull/84).

- R1 will identify the appropriate approvers with the affected package owners and record the remaining handoff confirmations under Q05.
- Q03 is resolved with the R1-reported registration acknowledgment and approved sprint boundaries and integration calendar. Q06 is resolved with the official soutenance on 2027-01-15. R01 tracks the remaining physical storage risk. Keep the other Proposed/TBD/Unassigned duties open until their owners are confirmed.

### Confirmed planning-document placement

GitHub issue #1 includes the generic deliverable text `apps/web/ and tests/e2e/ — Scope and individual work packages and test evidence`. The publisher applies those areas to R1 issues generally. S01-01's description and criteria concern planning, governance and a sample report. The team confirmed `docs/sprints/`, beside the canonical backlog and sprint guide, with a link from that guide. Q04 is resolved.

### Peer confirmations supplied by R1

- R2 — Khalid agreed to keep the document in `docs/sprints/` and close S01-01 with the remaining individual confirmations open in the decision log.
- R3 — Hamza agreed to keep the document in `docs/sprints/` and to close S01-01.
- R4 — Anass agreed to the placement and closure with the remaining confirmations open. He asked that the follow-up record Ismail's November 22 R5 confirmation.
- R5 — Ismail agreed to the placement and closure with the remaining confirmations open. His detailed R5 handoff confirmation is recorded separately in section 2.
