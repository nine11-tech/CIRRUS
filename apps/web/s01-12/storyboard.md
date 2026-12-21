# S01-12 — Teacher and administrator storyboard

Design for [issue #12](https://github.com/nine11-tech/CIRRUS/issues/12). The [canonical roadmap](../../../roadmap.html#s01-12) assigns R1 as owner, R3 and R4 as support, and records P1, 2 points and no formal dependencies. The accepted Step 2 UX specification supplies the screen IDs and interactions. The [merged S01-02 V1 rules](../../../docs/domain/attendance-rules.md) supply the attendance gates and synthetic outcomes at base `2f65efc498c8ad94cec05f1154488b52e57779d2`. The merged rules record R1 and R4 approval as pending.

- **AC1 — Replay the teacher journey with mock API responses.** The walkthrough below scripts the future replay and its expected results.
- **AC2 — Teacher and admin journeys, error paths and accessibility are shown in wireframes.** Use the [teacher journey](wireframes/teacher-journey.svg), [administrator journey](wireframes/admin-journey.svg) and [error states](wireframes/error-states.svg) with this text walkthrough. The design awaits review by R3 and R4.

## Fixture inputs and expected output

| Existing S01-02 fixture | Use in the storyboard |
| --- | --- |
| [official-roster.json](../../../tests/fixtures/attendance/official-roster.json) | `synthetic-module`, snapshot `synthetic-roster` version `1`, six synthetic students in official order. |
| [recognition-cases.json](../../../tests/fixtures/attendance/recognition-cases.json) | Happy path `reviewed-example`, event `synthetic-result-1`, bound to `synthetic-session` and roster v1. The other five cases drive alternatives below. |
| [review-decisions.json](../../../tests/fixtures/attendance/review-decisions.json) | Scripted human inputs, including the four resolutions, six decision reasons, and session reason “Explicit synthetic session review before finalization”. Actor `synthetic-reviewer`, time `2026-01-01T10:00:00Z`. |
| [expected-reviewed.csv](../../../tests/fixtures/attendance/expected-reviewed.csv) | Golden output for a future byte-for-byte comparison. Generate the CSV from the finalized decisions and official snapshot. |

The fixture field `event_id` identifies the result shown on screen, and `recognition_event_id` in the review identifies the same result. The review binds all of `session_id`, `snapshot_id`, `roster_version` and `recognition_event_id`. Project display labels, administrator identity, the “Mixed detections” sample selector and queued/processing transitions are storyboard examples. The sample selection points to the existing recognition case. The fixture files are local test examples. Production identity and authorization belong to Keystone, and this design uses simulated operation grants independent of the S01-08 proposal.

## Teacher walkthrough

| Screen | What the teacher sees and does | State, guard and recovery |
| --- | --- | --- |
| **T01 · Authentication** | Choose the synthetic teacher `synthetic-reviewer` and select **Sign in**. Successful sign-in moves focus to the T02 heading. | Show signing-in feedback, an empty identity list, or a labeled invalid-selection error. Expired or missing authentication from a protected screen returns here with a sign-in message (E01). |
| **T02 · Authorized module selection** | Choose the simulated project and `synthetic-module`. **Continue to session** opens T03. | Check current identity and project/module scope for listing, selection and direct entry. Show loading, no assigned modules, a retryable load error, or a scoped denial (E02). |
| **T03 · Session and official roster** | Review `synthetic-session`, `synthetic-roster` v1 and the six official rows before choosing **Continue to sample**. | Check session scope and load its exact snapshot. Show loading, retry for an unavailable roster, and block progression for a missing, empty or mismatched snapshot (E03). Keep the version and count near the roster heading. |
| **T04 · Synthetic sample submission** | Choose **Mixed detections** and submit the synthetic sample descriptor. **Non-biometric attendance information** directs the teacher to the institution’s alternative attendance process once defined. | Validate module submission permission and the selected predefined ID. Prompt when no sample is selected, announce acceptance, and prevent a second submission while pending. Keep the selection after a retryable interruption (E04). |
| **T05 · Recognition processing** | Follow the scripted **Queued**, **Processing** and **Completed** states. **Open human review** opens T06 for a complete result, including a valid zero-face result. | Check access and result binding. Display pending/no result, failed (E05a) and incomplete (E05b) states separately. A pending or absent result blocks finalization. Report malformed results and keep an already accepted valid result available (E09). |
| **T06 · Human review** | Show both duplicate flags, the unknown and ambiguous flags, and all six official rows. Resolve each flagged detection, give every student a reasoned P/A decision, confirm each A individually, and add a session review reason. **Review final decisions** opens T07 after validation. | Check the module review grant. Show loading and a “No flagged detections” state where applicable. A missing decision, blank reason, unconfirmed A or unresolved flag gives a linked summary (E07). Zero faces opens manual verification with an additional session-level reason (E06). A newer valid result requires a fresh review (E08). |
| **T07 · Attendance finalization** | Review the exact session, snapshot version and result, with **4 Present (P)** and **2 Absent (A)**. Before finalization, **Back to review** returns to T06. **Finalize attendance** opens a dialog with **Confirm finalization** and **Cancel**. | Retain valid decisions and flag resolutions on return to T06 when the reviewed result is still current. If a newer valid result has arrived, require a fresh review (E08). Recheck current permission, result binding, complete recognition, every reviewed decision and reason, and all flag resolutions. Show finalizing or a clear summary for invalid/stale review, permission denial or an already-finalized session. **Cancel** dismisses the dialog and returns focus to the opener on T07. Success opens T08 and locks the roster against ordinary editing. Repeated confirmation adds no second finalization or audit entry (E12). |
| **T08 · Authorized CSV export** | Show the finalized read-only rows in official order. **Download finalized attendance CSV** prepares the download. **Return to modules** returns to T02. **Reset demo** returns to T01. | On every request, check current authentication and export permission for the module derived from the trusted session and snapshot, then verify finalization. Show preparing, downloaded, retryable download failure, or an explanation when export is unavailable (E10–E11). A refusal returns no CSV. |

### Review the mixed fixture

The initial draft proposes P only for Alpha. Both of Alpha’s distinct detection IDs are flagged for the duplicate identity. The other five roster rows start as **Needs review**. For each flag, the authorized teacher can assign a verified roster identity or explicitly exclude the detection with a reason. An identity resolution still needs a separate attendance decision. The mixed example uses the four assignments below.

| Detection | Reviewed action | Scripted reason |
| --- | --- | --- |
| `face-known` | Verify SYN-001 (Alpha) and resolve its duplicate flag | Verified first detection |
| `face-duplicate` | Verify SYN-001 (Alpha) and resolve the second flag | Verified same student; one attendance row |
| `face-unknown` | Verify and assign SYN-002 (Beta) | Identity verified manually using synthetic evidence |
| `face-ambiguous` | Verify and assign SYN-005 (Epsilon) from candidates SYN-004 and SYN-005 | Verified Epsilon rather than Delta |

| Official order | ID and official name | Reviewed decision | Scripted reason |
| --- | --- | --- | --- |
| 1 | SYN-003 · Synthetic Student Gamma | P · confirm manually | Present verified by synthetic non-biometric roll call |
| 2 | SYN-001 · Synthetic Student Alpha | P · confirm proposed presence | Recognized student confirmed; duplicate resolved |
| 3 | SYN-006 · Synthetic Student Zeta | A · confirm individually | Absence explicitly confirmed by synthetic roll call |
| 4 | SYN-002 · Synthetic Student Beta | P · confirm after identification | Unknown face identified and presence confirmed |
| 5 | SYN-005 · Synthetic Student Epsilon | P · confirm after resolving ambiguity | Ambiguous identity resolved and presence confirmed |
| 6 | SYN-004 · Synthetic Student Delta | A · confirm individually | Absence explicitly verified independently of recognition |

A missing detection stays undecided until a human verifies attendance. The review also supports a reasoned correction of a proposed P, including a separately confirmed A when appropriate. A reasoned P or A is required exactly once per official student. When finalization succeeds, the CSV header is `student_id,student_name,status`. Output uses original snapshot order, official names, P/A values, standard CSV escaping, UTF-8 without BOM, and LF line endings with a final LF.

The future replay resets the simulated identity, recognition job and result, review, final rows, and audit, then shows T01 with the same scenario sequence available. A fixed clock and explicit job transitions make the replay repeatable.

### Attendance audit requirements

[BR-09](../../../docs/domain/attendance-rules.md) in the merged S01-02 V1 requires traceability for human reviews, identity resolutions, corrections, individually confirmed absences, and finalization. For each audited action, record who performed it (actor), when it occurred (time), what was done (action), the before and after values, and why (reason).

Carry this audit requirement into the production design. A05 illustrates one synthetic finalization entry under simulated audit visibility. Production administrator permissions and audit visibility remain team decisions.

## Administrator walkthrough

The administrator journey is read-only. Apply simulated project and module scope on each request, including direct navigation, with a separate audit visibility check. The demo authority supplies grants independently of navigation and role labels.

| Screen | What the administrator sees and does | State, guard and recovery |
| --- | --- | --- |
| **A01 · Administrator sign-in** | Choose a labeled synthetic administrator identity and sign in. | Announce pending sign-in, show no identities or invalid selection where appropriate, and return here on expiry. Focus the A02 heading on success. |
| **A02 · Project and module selection** | Choose a permitted project and module, then **View roster versions**. | Filter choices by scope and check direct access. Show loading, no assignments or retryable errors. Scoped denials go to A06. |
| **A03 · Official roster versions** | Scan the captioned table of permitted versions and sessions. Open a session or inspect its linked snapshot. | Check roster visibility, and show loading, no versions or a load failure. Use links that identify the target session or version. |
| **A04 · Session and roster snapshot** | Inspect finalized `synthetic-session` and its linked `synthetic-roster` v1, including the count and permitted rows. | Check both session and snapshot access independently. Show a missing-snapshot state with a route back to roster versions. Show the audit action only with its explicit grant. |
| **A05 · Permitted audit view** | Read permitted actor, time, action, subject, before, after and reason in a captioned table. The illustrated finalization row uses the review actor, timestamp and session reason from the fixture. | Show loading, no events, or denial. Limit the response to permitted audit fields. Exclude images, embeddings and secrets. |
| **A06 · Access denied** | Explain the scope denial and offer **Return to permitted modules**. | Use the same view for a denied direct entry, including denied audit access. Focus the denial heading. The denial response reveals no scoped roster, session or audit details. |

The [privacy requirements](../../../docs/security/privacy.md) and [threat model](../../../docs/security/threat-model.md) govern synthetic-only examples, project-scoped administration, data minimization and access checks. Production administrator permissions and audit visibility, roster snapshot timing and editing, deletion, post-finalization corrections, recognition thresholds, retention and the institutional non-biometric procedure remain team decisions.

## Alternative states and recovery

The [S01-02 acceptance scenarios](../../../tests/acceptance/S01-02-attendance.feature) and [test adapter cases](../../../tests/test_attendance_acceptance.py) distinguish stored examples from inputs constructed in tests. In the error wireframe, E01–E12 identify variants of the indicated teacher or administrator screens, with separate recognition frames E05a and E05b.

| Variant | Trigger and expected response | Recovery |
| --- | --- | --- |
| **E01 · T01/A01** | Sign-in selection is invalid or the session is missing or expired. Protected content is withheld. | Show the sign-in message and allow identity selection again. |
| **E02 · T02/A02/A06** | Module load failure, no assignments, or denied project/module on direct entry. Audit denial also uses A06. | Retry the load where appropriate or return to permitted modules. |
| **E03 · T03/A04** | Official snapshot is missing, empty or unavailable, or its binding mismatches the session. | Block progress. Retry a transient failure or return to permitted sessions or roster versions. |
| **E04 · T04** | Submission interrupted, denied or contains no approved sample selection. | Keep the chosen sample for retry after an interruption. Explain denial or prompt for a valid choice. |
| **E05a · T05** | `failed` / `synthetic-failed` has outcome `failed` and no detections. It blocks finalization, final audit and CSV export. | Announce the failure. Retry recognition with current module access, or return to sample selection. |
| **E05b · T05** | `incomplete` / `synthetic-incomplete` has outcome `incomplete` and includes partial detection `face-partial`. It blocks finalization, final audit and CSV export. | Announce the incomplete result. Retry for a complete result with current module access, or return to sample selection. |
| **E06 · T06** | `no-faces` / `synthetic-no-faces` is `completed` with an empty detections list. No attendance decision is prefilled. | Require explicit manual verification of the session, a separate `no_faces_reason`, and a reasoned decision for every roster student, with individual A confirmations. The T04 alternative attendance information is a separate route. |
| **E07 · T06/T07** | A reason or decision is missing, an A is unconfirmed, or a flag is unresolved. `low-confidence` / `synthetic-low-confidence` flags `face-low` (SYN-002). `outside-roster` / `synthetic-outside-roster` flags `face-outside` (SYN-999). Both leave all draft rows undecided. | Focus the linked error summary, resolve flagged detections by verified roster assignment or reasoned exclusion, and complete the six decisions. SYN-999 cannot become a roster row. |
| **E08 · T06/T07** | A newer valid result before finalization, illustrated by test-generated `synthetic-new-result`, makes the older review stale. | Open the new result and conduct a fresh review before confirming. |
| **E09 · T05/T06** | A result with repeated detection IDs, malformed detections/candidates, invalid outcome or assessment, or the wrong session/snapshot binding is rejected. The malformed replacement example uses test-generated `synthetic-invalid-result`. | Retain any prior accepted result and the review bound to it. Reject the new input without a new event receipt, partial audit or final attendance. A malformed collection cannot open E06. |
| **E10 · T08** | A current actor with export permission tries to export before human-reviewed finalization. | Return to review or finalization as appropriate. The refusal carries no CSV. |
| **E11 · T08** | The trusted target module is outside the actor's export scope, the export grant is missing or revoked, or access cannot be verified. Missing or expired authentication routes through E01. The wrong-module test uses `synthetic-other-module`. | Withhold CSV and protected details. Return to permitted modules or sign in again. Retry a generate/download failure only if authorization and finalization still hold. Review permission alone grants no export. |
| **E12 · T07/T08** | A repeat confirmation, an ordinary change after finalization, or a late result cannot alter the finalized roster. An identical event replay has no new attendance or audit effect. Reusing its ID with different content is rejected. | Keep the read-only result and original audit. Authorized export remains available under T08. |

## Accessibility annotations

- The proposed design target is WCAG 2.2 Level AA. Read the SVGs alongside the text walkthrough. The SVG controls depict the intended behavior of future native controls.
- Use headings, labels, fieldsets, native buttons and select controls, and tables with captions and headers. Include the student or detection in each control's accessible name. The keyboard follows the visible order. Keep focus visible and unobscured, including after navigation to a new heading or denial.
- Express **Needs review**, **Proposed P**, **Confirmed P**, **Confirmed A**, processing and error states in text. Announce meaningful progress, recovery and download outcomes through status messages. After failed validation, focus the error summary and link each item to its affected student, detection or input without clearing valid entries.
- Give the confirmation dialog a visible title. Place initial focus on **Cancel**, keep focus inside while open, and allow Escape and Cancel before confirmation. Return focus to the opener on dismissal and move it to the finalized heading on success.
- At narrow widths and on zoom, stack sections and controls in reading order. Keep a decision or detection action adjacent to its item and preserve understandable roster headings if the table scrolls. Keyboard completion, screen-reader announcements, contrast, zoom and reflow are future browser checks.
