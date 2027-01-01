# S03-24 · Checkpoint 2 evidence index

**Preparation · No live acceptance recorded.** 3 January 2027, 20:00–23:00 Africa/Casablanca.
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
| Placement and peak memory | Pending. Measure the selected data profile with APIs, UI, observability and guest overhead. Record replication separately. Preserve the 5 GiB host RAM reserve. |
| Cleanup, remaining resources, failures and retest owner/date | BLOCKED · designated host pending |

Replace each pending cell with a result, observed values, timestamp and link to
redacted evidence. Record failed, blocked and unrun checks separately. Keep
credentials, headers containing tokens, images, embeddings, model files, raw
browser traces, database dumps and Terraform state out of this index. Use
synthetic IDs for correlation. Do not infer a live pass from local tests.

## Audit gates for the integrated candidate · 22 December 2026

R1 coordinates evidence. Each lead records the integrated SHA, observation time
and redacted artifact link before changing a status. Local tests alone cannot
close a live gate. Keep the single-instance integration profile separate from
the replication and failover proof.

| Finding | Owner and support | Required proof | Status |
| --- | --- | --- | --- |
| A01 P0 | R2 / R3 | Keystone teacher completes /me, roster and authorized actions. Denied role, wrong module and revoked credential fail. | BLOCKED · grants |
| A02 P0 | R5 / R2 / R1 | Same-origin HTTPS sign-in, DELETE, discovery, job and result reads work with mocks off. Internal processing stays private. | BLOCKED · live gateway. #180 (in dev) defines the routes the UI calls, not yet applied to a k3s |
| A03 P0 | R3 | Fresh install and dev upgrade preserve the seven earlier migrations, add runtime and retention in order, then reapply cleanly and create a session. | PENDING · local fresh install only (`33f7f23`, ten migrations). Upgrade and reapply unverified on the designated host |
| A04 P0 | R3 / R5 | Integrated API publishes photo.stored through Kafka with ACK, published timestamp, consumed offset and independent finalization relay. | BLOCKED · Kafka. Attendance dispatches photo.stored itself; the local runs used a stand-in producer only |
| A05 P0 | R4 / R5 | Startup refuses missing persistence. Protected job and result reads after restart match the original photo and roster. | BLOCKED · runtime wiring |
| A06 P0 | R4 / R1 | Pinned matcher processes authorized synthetic pixels, flags unknowns and duplicates, handles no face safely and yields reviewed golden bytes. | BLOCKED · matcher |
| A07 P0 | R5 / R2 | Render workloads and probes. Measure placement, init peaks, web and telemetry within 5,120 MiB on general with one PostgreSQL and one Kafka. Record separate HA decision. | BLOCKED · capacity and chart |
| A08 P1 | R3 / R4 | Upload A then B. Deliver A late and prove it cannot replace the chosen photo even with a fresh revision. | PENDING · local REST regression only (`33f7f23`). Live ordering unverified |
| A09 P1 | R3 | Actual uploader-generated synthetic ID passes scoped cleanup. Show expiry, object absence, audit and handling of receipts and pending jobs. | BLOCKED · naming |
| A10 P1 | R2 / R3 / R4 | Record co-teacher delegation policy and two-teacher allow/deny results for job, review, finalize and CSV across and within modules. | PENDING · policy |
| A11 P1 | R5 / R2 | Verified Kafka TLS on all producers and consumers. Demonstrate wrong CA, wrong host and plaintext rejection. | BLOCKED · transport |
| A12 P1 | R1 / R2 | On the integrated host, time out an upload (60 s deadline) and a review and finalize (15 s), show the UI freed and Retry resending the same Idempotency-Key. Show local clear with an unconfirmed-revocation warning on DELETE failure, then 204 and denied token reuse on real Keystone. | PENDING · local unit and REST regressions only. Live timeout, revocation and rejected reuse unverified |
| A13 P1 | R4 / R5 | Stop after durable save before ACK, expire source, restart and prove one logical completion with confirmed offset and no lost result. | PENDING · crash replay |
| A14 P1 | R2 / R5 / R1 | Timed reboot, isolated restore and rollback preserve previous rows, allow a new reviewed golden export and leave cleanup evidence. | PENDING · designated host |
| A23 P1 | R5 / R1 | Through ingress upload a valid 10 MiB image plus framing, reject one byte over the file limit and verify no rejected upload event. | BLOCKED · live ingress. #180 allows 10 MiB plus 64 KiB of multipart framing |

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

## R3 preparation for the integrated candidate · 26 December 2026

The checked-in synthetic roster is SHA-256
`8b20617ff7e4d58ccb31f291f468c02ae05ee1cf380df0bbdbd44c19e4a30ccb`;
the reviewed golden CSV is SHA-256
`ce074b3e3154bd018a1f53032d201dabbe3e03cbab3335c62fa89d234cb161d4`.
The roster and CSV both list `SYN-003`, `SYN-001`, `SYN-006`, `SYN-002`,
`SYN-005`, `SYN-004` in that order. Recompute both hashes from the integrated
candidate's committed files before the run, and compare the actual reviewed
export byte for byte with that candidate's CSV. These local fixture checks are
not evidence that the deployed roster or export exists.
The frozen photo is `generated-two-faces.png` from `s02-09-fixture-v1`,
SHA-256 `f9906307bfa76ba8f8435d9cdbf82881e33585d23e9b6f82c301a8f7e4e49793`.
It depicts two fictional adults and is not committed. The golden P/A values
are predefined human decisions, not recognition results.

Follow the current [#158 release acceptance runbook](https://github.com/nine11-tech/CIRRUS/pull/158)
for the ordered live procedure; this index records R3's evidence boundaries.

1. Keep the #61 integration release at PostgreSQL x1 and Kafka x1. The #60 HA
   profile is a separate exercise. Confirm #57 and #58, the exact candidate,
   images pinned by digest and release-specific role and chart configuration before use.
2. The scoped `cirrus-admin` implementation in
   [#204](https://github.com/nine11-tech/CIRRUS/pull/204) is merged; its live
   Keystone policy, provisioning and authorization remain unverified. Only after
   deployment and verification, an authorized operator may use the merged #202's documented
   `scripts.kubernetes.import_demo_roster` helper with a protected admin token,
   `CIRRUS_DATA_MODE=synthetic`, the real gateway CA and `--read-token-file`.
   Mutation requires **both** `--apply` and `--admin-token-file`; without both,
   the helper refuses the operation. The base URL must be exactly
   `https://<floating-IP>/api/v1/students` (no query, user info or alternate path),
   and the gateway certificate must cover that IP in its SAN.
   Run it, the browser and the burst client from Khalid's existing approved runner,
   not a new client VM. Run the roster helper on Linux (or inside Linux WSL/container
   on the same runner): `services.auth.keystone.private_bytes` uses `os.O_PATH`.
   Both token files must be absolute normalized paths with no symlink in any
   component, regular files owned by the executing user, mode `0400` or `0600`,
   exactly one hard link and at most 16 KiB. Use private Linux filesystem paths,
   not shared mounts that cannot enforce these permissions. The proposed 2 GiB
   client VM allocation would leave 12.7% free,
   below the 15% physical-memory reserve. Before the run, R2 must confirm the
   runner's exact observed source /32 and CA- and IP-verified HTTPS reachability
   to the allocated gateway floating IP. Allow TCP 443 only from that runner /32
   for the approved run window; if the path fails, the run remains no-go, without
   widening the rule. First run the helper in read-only mode:

   ```sh
   CIRRUS_DATA_MODE=synthetic python3 -B -m scripts.kubernetes.import_demo_roster \
     --base-url "$STUDENTS_HTTPS_BASE_URL" --ca-file "$GATEWAY_CA_FILE" \
     --read-token-file "$ROSTER_READ_TOKEN_FILE"
   ```

   An exact existing roster is verified with exit 0 and needs no write. On a
   fresh deployment, HTTP 404 is the expected **nonzero** result (exit 1), with
   the exact diagnostic `Roster check refused: current roster read returned HTTP 404; no import performed`.
   This is not a successful preflight and must not be treated as one by an
   automated gate. Only after the operator verifies that it is the expected
   empty deployment, scoped authorization and CA/IP checks pass, and the
   intended fixture is approved, run:

   ```sh
   CIRRUS_DATA_MODE=synthetic python3 -B -m scripts.kubernetes.import_demo_roster \
     --base-url "$STUDENTS_HTTPS_BASE_URL" --ca-file "$GATEWAY_CA_FILE" \
     --read-token-file "$ROSTER_READ_TOKEN_FILE" \
     --apply --admin-token-file "$ROSTER_ADMIN_TOKEN_FILE"
   ```

   The helper verifies the exact ordered current roster and stops on denial or
   conflict. Any unexpected nonzero exit or diagnostic is no-go. A partial `--apply` (for
   example after module creation but before enrollment completes) is not
   resumable: a retry can encounter an existing module and refuse. Stop, record
   the sanitized failure and coordinate an authorized clean synthetic Students
   deployment/restore before retrying; do not delete or overwrite live data or
   bypass authorization by writing another service's database. Following the [Auth roster administrator instructions](../../../services/auth/README.md),
   delete the temporary bearer file, remove the user from the group, delete the
   temporary `cirrus-admin` user and verify revocation. No real roster load is reported here.
3. Record the actual login and grants without credentials. Compare
   `attendance_api`, `attendance_finalizer` and `students_api` against the
   candidate's respective files in `database/roles/`; they are the authoritative
   expected privileges, including column-level grants. Read-only operator checks
   should capture `session_user`, `current_user`, and `pg_roles` flags
   `rolsuper`, `rolcreaterole`, `rolcreatedb`, `rolbypassrls`, `rolreplication`,
   `rolinherit` and `rolcanlogin`,
   plus schema, table, column and function privileges. Verify, among other
   boundaries, that Students has no Attendance writes, Attendance has no Students
   writes, and the finalizer has no `INSERT` on its outbox and can update only
   delivery-state columns. Also check ownership and inherited memberships; a
   list of direct GRANT statements alone does not prove effective privileges.
   The live privilege results are pending.
4. Option A uses `https://<floating-IP>/api/v1/...` and the trusted gateway CA.
   R2 must test from an approved pod with a client that verifies the certificate
   and IP identity, against the actual allocated address. Record TLS success,
   endpoint and HTTP status; an authenticated API call may be needed to establish
   routing. Also record wrong-CA and wrong-IP rejection. Do not disable
   certificate or hostname verification. Under the [owner decision on #61](https://github.com/nine11-tech/CIRRUS/issues/61#issuecomment-8130821510),
   the runner's observed /32 is separate from the one approved general-pool pod
   source /32. R2 observes the pod source, adds exactly that TCP 443 /32 rule,
   immediately runs the CA- and IP-verified HTTPS probe, and removes the rule if
   it fails. Do not allow a wider subnet. Both paths remain unverified.
5. The runner uses the teacher account to enter the predefined P/A decisions in
   the [January 3 review plan](https://github.com/nine11-tech/CIRRUS/issues/61#issuecomment-8098226295)
   (local [exact copy](s03-24-review-plan.json), SHA-256
   `1fe6f4ce84bf541ba5c95501935182f16c9b48350a7227bede04e1a033080214`).
   Resolve the actual live face IDs using the plan's unlinked default; do not
   attribute identity or attendance decisions to recognition. The mock-only
   `review-decisions.json` must not be submitted to the live run. Capture export
   status, content type, six ordered rows, byte comparison and both hashes.
6. Agree the burst count, rate, timeout and replica cap before starting. The
   existing `scripts/kubernetes/burst_collect.py` samples lag and Ready replicas
   and independently reconciles acknowledged upload IDs with published events,
   terminal outcomes, DLQ and finalizations. Use its `--tls-ca` option for Kafka
   and the documented bounded uploader with the trusted gateway CA. Preserve
   timestamped baseline, rising lag, scale-up within cap, sustained zero lag
   after uploads complete, and independent accepted-to-terminal reconciliation.
   Missing, duplicated, failed or DLQ outcomes must be reported rather than
   inferred away from a zero lag. No burst or live integration result is claimed.

PRs #202, #204, #205, #208 and #209 are merged, not verified as deployed.
Candidate X `4615b4d9f3f5ed326e1953814b56e1bfdbd98e04` was announced on
[#61](https://github.com/nine11-tech/CIRRUS/issues/61#issuecomment-8165791221)
from dev `69c4380` plus #179; #153 is included. Do not push to X. Candidate Y,
published image digests, real gateway and Keystone observations remain
outstanding; the final integrated SHA and live evidence belong in the shared
run record. Store sanitized captures in the controlled untracked evidence directory
described in [release acceptance](../../operations/release-acceptance.md);
never record credentials, tokens, images, embeddings or raw database dumps.

## Local REST rehearsal · 23 December 2026, after the #173 reviews

At `d3af16d` (dev `3ed8d90` merged in) the harness ran from 21:26:58 to 21:28:49 UTC with
the REST build, MSW off and synthetic data. All seven tests passed, including the 10/10
walkthrough stages. The image came from the new
[Dockerfile](../../../tests/integration/r1_rest/Dockerfile).
**No designated-host, Kafka or burst acceptance is claimed.**

- **Lost session creation (new test):** Attendance committed the session and the browser lost
  the answer. Retry sent the same key and body, did not read the roster, and got the same
  session ID with 201. The newer roster was a simulated answer in the browser, not a change
  in Students.
- **Retention rights:** PostgreSQL reported `retention_jobs SELECT` as the only right of
  `attendance_api` on the retention ledger. The runner now stops on any other result.
- **Counts:** 5 sessions, 5 photos, 5 recognition results, 2 finalizations, 2 finalization
  outbox rows and 17 audit rows. The extra session and audit row come from the new test.
  0 of 5 photo.stored rows stayed unpublished.

The stand-ins are the same as in the next section. The harness still has its own grants,
broader than the role in #182, so this run does not prove that the deployed role is enough.

## Local REST rehearsal · 23 December 2026, on merged dev

One checkout supplied every service and all migrations; `--tree` was not used. The REST
build ran with MSW off and synthetic data. Each run passed all six tests, including the
10/10 walkthrough stages.
**No designated-host, Kafka or burst acceptance is claimed.**

| Commit | UTC | Dev merged in | Migrations, each applied once |
| --- | --- | --- | --- |
| `3880671` | 20:28:09 to 20:30:04 | `4aef481` (#147, #172, #180, #141) | 8 |
| `33f7f23` | 20:42:51 to 20:44:43 | `3ed8d90` (adds #149) | 10 |

#149 added a retention ledger, which the harness's grant on all Attendance tables also
covered. `33f7f23` limits the Attendance login to reading `retention_jobs`. No retention
cleanup ran.

Row counts were the same in both runs: 4 sessions, 5 photos, 5 recognition results, 2 finalizations, 2 finalization
outbox rows and 16 audit rows. 0 of 5 photo.stored rows stayed unpublished. Export returned
409 before finalization, and the reviewed CSV then matched the golden file byte for byte.

Every method and path the walkthrough recorded was compared with the #180 route rules and
is routed. This is a comparison of rules, not a run through Traefik.

Still stand-ins: Keystone sign-in, validation, grants and revocation; the Kafka producer
and broker; the detections; and the gateway, a local same-origin proxy. The generated PNG
contains no face. The runner stopped all processes and removed its containers and run
directory.

## Local REST rehearsal · 23 December 2026, before the merges

The harness at `6ac6cdb` ran twice with the REST build, MSW off and synthetic data.
Each run passed all six tests, including the 10/10 walkthrough stages.
**No designated-host, Kafka or burst acceptance is claimed.**

| Case | UTC | Attendance and migrations |
| --- | --- | --- |
| Before #147 merges | 12:12:32 to 12:14:25 | This branch, which contains dev `62663b6`, with `--tree` on a separate #147 checkout at `50a72b9`. |
| After #147 merges | 12:14:25 to 12:16:13 | Throwaway local merge of dev `62663b6`, #147 `50a72b9` and this branch, without `--tree`. The merge was not pushed. |

In both cases `database/migrate.py` applied the same eight migrations, and its
history listed each one exactly once, `attendance/003_service_runtime.sql` last. The
previous harness ran 003 a second time as raw SQL. On a chain that already contains
003 that fails with `relation "photo_session_binding_unique" already exists`.

Row counts were the same in both cases: 4 sessions, 5 photos, 5 recognition results,
2 finalizations, 2 finalization outbox rows and 16 audit rows. 0 of 5 photo.stored rows
stayed unpublished. The reviewed CSV matched the golden file byte for byte.

Still stand-ins: Keystone sign-in, validation, grants and revocation; the Kafka
producer and broker; and the detections. The generated PNG contains no face, so these
runs say nothing about recognition. The runner stopped all processes and removed its
containers and run directory.

## Local REST rehearsal · 22 December 2026, refreshed

From 21:14:12 to 21:16:02 UTC the REST walkthrough passed 10/10 stages and all
five separate tests, including the new late-result test. The harness at `3189ed3`
(PR #173 `47680b0` merged with dev `62663b6`) ran the REST build with MSW off
against the separate #147 checkout `c851a41`. Only synthetic data was used.
**No designated-host, Kafka or burst acceptance is claimed.**

| Change and observation | Limits |
| --- | --- |
| #147 now requires `photo_producer` with uploads and starts its own photo dispatcher. The previous harness failed: Attendance exited at startup. | The harness supplies a **STAND-IN producer and broker**: a local HTTP hand-off to the real RecognitionWorker. The outbox-reading relay and its database login were removed. |
| The #147 dispatcher marked every photo.stored row published after the stand-in acknowledgement. 0 of 5 rows stayed unpublished. | No Kafka publish, broker ACK, partition, offset or lag. |
| Late result: delivery was held while photo A was uploaded in one tab and photo B in a second tab. A's result then completed. #147 returned 409 to A's reconciliation and the UI showed a specific "newer photo" error with no review opened. The second tab reconciled B (200) and saved a draft. | Same two-tab browser, local stand-in delivery timing. This covers A08 locally only. |
| PostgreSQL ran seven merged migrations plus the #147 SQL. Counts: 4 sessions, 5 photos, 5 recognition results, 2 finalizations, 2 finalization outbox rows, 16 audit rows. | Keystone, inference and token revocation remain stand-ins as below. |

The runner stopped all processes and removed its four containers and run directory.

### Earlier local run

From 15:12:12 to 15:13:04 UTC the [REST walkthrough](../../../apps/web/e2e/rest/walkthrough.spec.ts)
passed 10/10 stages and the separate recovery test. The [local harness](../../../tests/integration/r1_rest/README.md)
ran the REST build with MSW off, merged dev `29390c8` including #175 and
the separate #147 checkout `6e5c084`. Only synthetic data was used.
This supersedes the 21 December run that simulated the Recognition API.
That run used `06fe916`. The later `fix/S03-24-audit-r1` commits change client deadlines, CSV checks,
identity screening, harness roles and report redaction. Record a new run before citing them.
**No designated-host or burst acceptance is claimed.**

| Component | Local observation and limits |
| --- | --- |
| REAL Auth and Students | Auth returned the synthetic scope. Students supplied six rows in official order. All identity and permission checks depended on fixed grants. |
| STAND-IN Keystone teacher role and validation · Khalid | Fixed teacher and service permissions replaced live Keystone grants and validation. |
| STAND-IN /identity/v3 · Khalid | Local password sign-in and DELETE acknowledgement. No revocation enforcement. The browser used a local gateway. |
| SUBSTITUTE for dev Attendance · Hamza | Unmerged #147 CLI and runtime migration. Actual session creation, roster binding, upload, reconciliation, review, finalization and export ran against this checkout. |
| REAL Swift and PostgreSQL | Local SAIO with TLS and TempAuth stored generated PNGs. PostgreSQL ran seven merged migrations plus #147 SQL. That run used the administrator for Students, Attendance and the local relay. The revised harness configures separate logins. |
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

- **Hamza (mizolah123)** owns photo.stored and attendance.generated delivery through the
  real Kafka broker.
- **Khalid (khalidfaqir)** owns the Keystone host name and CA behind the /identity/v3
  route, and live teacher permissions across Auth, Students and Attendance.
- **Anass with R1 and Ismail** still need designated-host #61 evidence with
  model inference, broker delivery, event correlation, export refusal and the bounded burst.
