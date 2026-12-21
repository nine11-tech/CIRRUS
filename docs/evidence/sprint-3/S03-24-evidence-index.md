# S03-24 · Checkpoint 2 evidence index

**Draft · No live acceptance recorded.** 3 January 2027, 20:00–23:00 Africa/Casablanca.
Khalid (R2) leads integration on the designated PC. Abderrahman (R1) coordinates
acceptance. Anass (R4) owns [#61](https://github.com/nine11-tech/CIRRUS/issues/61).
Use the [roadmap](../../../roadmap.html#s03-24) and [approved host budget](../../sprints/S01-18-integration-coordination.md).

## Shared run record

| Field | Fill from the designated host |
| --- | --- |
| Run ID, local and UTC start/end, operator and witness | BLOCKED · designated host pending |
| Integrated Git SHA, CI URL, chart version/revision and image digests | BLOCKED · designated host pending |
| Authorized synthetic fixture ID, roster snapshot/version, model revision/checksum | BLOCKED · designated host pending |
| Host readiness, VMware crash review, recovery point and rollback owner | BLOCKED · designated host pending |
| Physical backing storage before each heavy operation | Pending. Record time, free bytes, growth estimate, rollback headroom and go/no-go. Preserve 20 GiB beyond growth and rollback. |
| Placement and peak memory | Pending. Verify the replicated data tier fits with the APIs, UI, observability and guest overhead. Preserve the 5 GiB host RAM reserve. |
| Cleanup, remaining resources, failures and retest owner/date | BLOCKED · designated host pending |

Replace each pending cell with a result, observed values, timestamp and link to
redacted evidence. Record failed, blocked and unrun checks separately. Keep
credentials, headers containing tokens, images, embeddings, model files, raw
browser traces, database dumps and Terraform state out of this index. Use
synthetic IDs for correlation. Do not infer a live pass from local tests.

## Evidence by issue

| Issue and lead | Prerequisites | Evidence to capture | Result and artifact link |
| --- | --- | --- | --- |
| [#57](https://github.com/nine11-tech/CIRRUS/issues/57) S03-20 · Khalid | #21, #36, #49 | Heat stack ID, Glance image, Terraform network, Nova guest IDs and Ready nodes. Record control/general/recognition RAM of 4/6/8 GiB and vCPUs of 2/2/4. | BLOCKED · designated host pending |
| #57 · redeployment | First stack healthy | First teardown and cleanup, second stack ID, timings, repeated Ready and budget checks. | BLOCKED · designated host pending |
| [#58](https://github.com/nine11-tech/CIRRUS/issues/58) S03-21 · Ismail | #48, #55, #57 | Helm revision and readiness of auth, students, recognition, attendance, notifications, PostgreSQL and Kafka. Verify gateway routing to intended APIs and private data endpoints. | BLOCKED · designated host pending |
| #58 · release integrity | Running release | Compare deployed image IDs with release digests. Link tracked-file secret check and secret reference verification without values. | BLOCKED · designated host pending |
| [#59](https://github.com/nine11-tech/CIRRUS/issues/59) S03-22 · Anass with Khalid | #53, #54, #58 | Record Swift encryption middleware status and evidence of ciphertext on disk. Compare synthetic original and authorized API read hashes. Show encrypted PostgreSQL volume mapping. | BLOCKED · designated host pending |
| #59 · transit with Ismail | Configured TLS | For gateway, PostgreSQL and Kafka, pair successful trusted TLS connections with refused plaintext attempts on reachable endpoints. | BLOCKED · designated host pending |
| [#60](https://github.com/nine11-tech/CIRRUS/issues/60) S03-23 · Hamza | #56, #58 | PostgreSQL primary failure, fencing, promotion, committed IDs/checksums before and after, replication positions, successful new writes, recovery time and restored redundancy. | BLOCKED · designated host pending |
| #60 · broker with Ismail | PG healthy again | One broker interruption, leader and in-sync replicas before/during/after, acknowledged writes during outage, offsets, recovered records and time. Reconcile committed attendance and state single-host limits. | BLOCKED · designated host pending |
| [#61](https://github.com/nine11-tech/CIRRUS/issues/61) S03-24 · Anass with R1 | #47, #50, #58 | Browser with mocks off, upload receipt, private Swift reference, photo.stored, job/result and recognition.completed, PG reconciliation, human reviewer and reason, pre-finalization export refusal, finalization and one logical attendance.generated. Link trace by correlation ID. | BLOCKED · designated host pending |
| #61 · CSV with R1 | Human finalization | Record HTTP status, content type, order, unique row count and byte comparison with the approved golden file. Capture expected and actual SHA-256. | BLOCKED · designated host pending |
| #61 · burst with Ismail | Stable release and authorized bounded workload | Record input count/rate, timeout, scaler threshold and cap, timestamped lag and Ready replicas from baseline through scale-up and drain. Reconcile accepted IDs to terminal outcomes, duplicates, losses and DLQ. No automated finalization. | BLOCKED · designated host pending |

The [golden CSV](../../../tests/fixtures/attendance/expected-reviewed.csv) at
`fdba1f7` has six roster rows and SHA-256
`ce074b3e3154bd018a1f53032d201dabbe3e03cbab3335c62fa89d234cb161d4`.
Recheck it at the release SHA. A passing burst shows rising lag, more Ready
replicas within the configured cap, lag returning to zero and no lost jobs.

## Local REST rehearsal · 21 December 2026

The earlier #133 Compose-only check stopped before sign-in. The new local
[walkthrough](../../../apps/web/e2e/rest/walkthrough.spec.ts) used the
[rehearsal gateway](../../../tests/integration/r1_rest/README.md) and the
#173 REST build with MSW off. Attendance ran from #147 at `6e5c084`.
The host ran Chromium, Node 24.22.2 and Python 3.14. Attendance ran in
the local Python 3.12 image. Only synthetic inputs were used.

The run from 19:44:30 to 19:45:13 UTC completed 10/10 walkthrough stages.
REAL describes the local component exercised. All service authorization
used STAND-IN validation and fixed grants. Recognition input was a STAND-IN
even when the receiving service was real. No live criterion receives credit.

| Stage | Kind | Local observation |
| --- | --- | --- |
| 1. Keystone sign-in and token validation | STAND-IN | Synthetic project-scoped sign-in. |
| 1. Auth identity | REAL | Auth returned the teacher scope. |
| 2. Modules and current roster | REAL | Students returned six ordered rows. |
| 3. Session and snapshot | REAL | Attendance bound the Students snapshot. PostgreSQL ran seven migrations. |
| 4. Upload | REAL | Attendance stored a generated PNG in local Swift SAIO with TLS and TempAuth. |
| 5. Job discovery, polling and result | STAND-IN | Recognition served contract detections bound to a stored photo. |
| 6. Reconciliation and partial draft | REAL | Attendance returned no previous review, then accepted a reasoned draft with one student undecided. |
| 7. Reload and submit | REAL | After signing in again and entering the ID, the teacher recovered the draft, finished the missing decision and submitted a complete review. |
| 8. Reload and finalize | REAL | Reopening the reviewed session showed 4 P and 2 A. Explicit confirmation created one finalization. |
| 9. Export | REAL | Same-origin response included the attachment filename. Download matched the six-row golden CSV byte for byte. |
| 10. Sign-out | STAND-IN | Keystone stand-in returned 204 for revocation. |
| Event delivery, worker inference and burst | BLOCKED | Kafka and workers were absent. Neither outbox was dispatched. |
| Designated-host acceptance, including premature export denial | BLOCKED | No live cluster run or #61 acceptance. |

A separate STAND-IN fault test intercepted draft writes for network failure,
403, 404, 412 and 401. The browser retained the edits through cancellation
and same-teacher reauthentication, then saved to real Attendance. Across
both tests PostgreSQL recorded two sessions, two stored photos, two
unpublished photo events, one finalization outbox row and nine audit rows.
The runner stopped its processes and removed its containers and run folder.
The harness uses a database superuser and a local Attendance image.

## Outstanding integration work

- **Attendance (mizolah123)** owns #147 integration and photo outbox delivery.
  The v1 contract has no session list or flag reason enum. Reopen by ID.
  The browser derives display labels only for detections Attendance flags.
- **Recognition (nine11-tech)** owes the HTTP discovery, job and result
  routes backed by the worker and the Kafka path.
- **Keystone and Auth (khalidfaqir)** need an approved same-origin browser
  sign-in route and live teacher grants beyond upload.
- **Anass with R1 and Ismail** still need the #61 designated-host run,
  event correlation, export refusal and bounded burst evidence above.
