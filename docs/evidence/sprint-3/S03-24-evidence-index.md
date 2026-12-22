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

## Local REST rehearsal · 22 December 2026

From 15:12:12 to 15:13:04 UTC the [REST walkthrough](../../../apps/web/e2e/rest/walkthrough.spec.ts)
passed 10/10 stages and the separate recovery test. The [local harness](../../../tests/integration/r1_rest/README.md)
ran the REST build with MSW off, merged dev `29390c8` including #175 and
the separate #147 checkout `6e5c084`. Only synthetic data was used.
This supersedes the 21 December run that simulated the Recognition API.
**No designated-host or burst acceptance is claimed.**

| Component | Local observation and limits |
| --- | --- |
| REAL Auth and Students | Auth returned the synthetic scope. Students supplied six rows in official order. All identity and permission checks depended on fixed grants. |
| STAND-IN Keystone teacher role and validation · Khalid | Fixed teacher and service permissions replaced live Keystone grants and validation. |
| STAND-IN /identity/v3 · Khalid | Local password sign-in and DELETE acknowledgement. No revocation enforcement. The browser used a local gateway. |
| SUBSTITUTE for dev Attendance · Hamza | Unmerged #147 CLI and runtime migration. Actual session creation, roster binding, upload, reconciliation, review, finalization and export ran against this checkout. |
| REAL Swift and PostgreSQL | Local SAIO with TLS and TempAuth stored generated PNGs. PostgreSQL ran seven merged migrations plus #147 SQL. Students, Attendance and the local relay used the administrator. |
| STAND-IN photo.stored delivery · Hamza | Local relay read actual Attendance outbox envelopes. No Kafka publish, acknowledgement, offset or lag measurement. Both photo events stayed unpublished. |
| REAL Recognition worker and persistence | Worker fetched, verified and decoded the Swift objects. PostgresResults wrote two terminal results for two photos. **STAND-IN inference** used contract detections. No model accuracy evidence. |
| REAL Recognition HTTP · #175 | API read PostgreSQL with SELECT and verified the Attendance binding over local HTTPS. Discovery and result reads passed. A direct job-by-ID probe returned 200 and matched the reopened result. |
| Human review with #147 | Saved a partial draft, recovered it by ID after reload, submitted the complete review and reopened it. An authenticated export probe returned 409 before finalization. Separate confirmation finalized 4 P and 2 A. HTTP 200 download matched the six-row golden file byte for byte. |
| STAND-IN draft failures | Playwright intercepted network loss, 403, 404, 412 and 401. Edits survived cancellation and reauthentication before a successful #147 save. |

Across both tests the runner counted two sessions, one finalization, one
finalization outbox row and nine audit rows. It stopped the processes and
removed the four containers and run directory. No recognition.completed
or attendance.generated delivery was tested.

### Contract review

No UI wire mismatch found. The V1 contracts were unchanged from `00846f2`.
[Discovery](../../../services/recognition/api.py#L103) can return an empty
list before [terminal persistence](../../../services/recognition/read_store.py#L40).
The old harness fabricated queued and running states. The [job decoder](../../../apps/web/src/api/photo-contract.ts#L46)
already handles terminal jobs and [empty lists](../../../apps/web/src/api/photo-contract.ts#L67).
The [result decoder](../../../apps/web/src/api/rest-contract.ts#L130) accepted the stored result.
The [HTTPS requirement](../../../services/recognition/bindings.py#L21) affects
the harness only. A local TLS proxy fronts the loopback Attendance service.

## Outstanding integration work

- **Hamza (mizolah123)** owns #147 integration and photo.stored dispatch.
- **Khalid (khalidfaqir)** owns the same-origin /identity/v3 route and live
  teacher permissions across Auth, Students and Attendance.
- **Anass with R1 and Ismail** still need designated-host #61 evidence with
  model inference, broker delivery, event correlation, export refusal and the bounded burst.
