# S04-18 preliminary acceptance runbook

[#79](https://github.com/nine11-tech/CIRRUS/issues/79) is **OPEN**. This procedure is for independent review and synthetic rehearsal. Both final deployments are **NOT RUN**. Execute the live steps only in a separately authorized integration session after all applicable preflight stops clear. R1 owns acceptance. R2 owns OpenStack and infrastructure, R3 owns backend data, application authorization and S03-14 observability with R5 support, R4 owns recognition and biometric privacy, and R5 owns platform, Kafka and QA. [Canonical roadmap](../../roadmap.html#s04-18) · [Official brief](../../docs/source/requirements.docx) · [Brief text](../../docs/source/requirements.txt)

## Verified inputs and evidence status

Remote `dev` was verified at `b3c202e125b819fda54dd64d75277d93ec3c0f09`. All six PRs below were open at their listed heads. The integration freeze applies. The SHA is the preparation baseline. Agree on and record the exact integrated release candidate before either real run.

| Status | Source | Usable scope |
| --- | --- | --- |
| Merged implementation | #145 on baseline | S04-15 policy, fixture/live validator and signed manifest protocol. Baseline also contains DevStack/Terraform/Heat definitions, Swift transcript evaluator, local TLS controls, REST/Kafka contracts and synthetic web replay. #120's workload charts were reverted by #144. |
| Frozen PR implementation | [#133](https://github.com/nine11-tech/CIRRUS/pull/133) `e357baa9e5d93a2ef3a7436fe8b836f7d0f17ecb` | Synthetic photo upload, result binding, review and export. |
| Frozen PR implementation | [#153](https://github.com/nine11-tech/CIRRUS/pull/153) `8d8ee50cbf7c14f39735bffe018e23ea8d7be9d0` | S04-07 runner and S04-08 checks. Deployment mode exits 2 with `live_adapter_and_observed_provenance_unavailable`. |
| Frozen PR implementation | [#150](https://github.com/nine11-tech/CIRRUS/pull/150) `a1faa8c774d0c92dde2b7c0449925c39eee91592` | Additional S04-15 regression coverage. |
| Frozen PR implementation | [#156](https://github.com/nine11-tech/CIRRUS/pull/156) `e6252a03cc6189a617a4ec9f8cea0a6a01480533` | Architecture diagram generated from synthetic inventory. |
| Frozen PR implementation | [#157](https://github.com/nine11-tech/CIRRUS/pull/157) `6f6d189edf5840102d569a5b21d3c7910d628ed0` | Preliminary five-speaker deck. |
| Frozen PR implementation | [#155](https://github.com/nine11-tech/CIRRUS/pull/155) `afc23126345660c4d405e45eff03a845456a61ba` | Hosted web CI. Runner tests required once the runner exists. |
| Synthetic verification | Existing fixtures and this local rehearsal | Validates report handling, coverage and rejection paths. Fixture origin stays `fixture`. |
| Pending integration | Dependency matrix below | Candidate live run, capture, performance plan freeze and independent review still required. |
| Observed real evidence | S02-17 and S02-18 historical checkpoints | Limited in-place OpenStack checks and scoped Terraform observations. Preserve these records. Zero qualifying S04-18 deployments. |

Historical evidence reuse follows the [S04-15 release runbook](../../docs/operations/release-acceptance.md#reuse-an-earlier-checkpoint). Verify ancestry, exact tracked inputs and effective settings, and obtain the signed artifact-specific review required for changed inputs or Helm image digests. S04-18 runtime evidence is candidate-specific.

## Dependency and blocker matrix

All seven direct dependencies were open on verification. The additional gates here explain their prerequisites or other evidence needed by the brief and release checklist. Use the [machine-readable evidence map](S04-18-evidence-map.json) for each criterion, brief requirement and mandatory test.

| Dependency or gate | Owner | Required before acceptance |
| --- | --- | --- |
| S03-22 / #59 | R4 with R2/R5 | Real Swift ciphertext/authorized plaintext, PostgreSQL volume encryption, and refusal of plaintext gateway, database and broker connections. Scoped Swift access and retention also need S03-06/S04-04 observations. |
| S03-23 / #60 | R3 with R5 | Approved replication/failover procedure, committed-data comparisons and both recovery timings. Record load balancing and the physical single-host limit. |
| S03-24 / #61 | R4 with R5/R3 | Full reviewed golden export and burst lag/replica/job evidence. Requires S03-10, S03-13 and S03-21. |
| S04-07 / #68 | R1 with R2–R5 | Authorized live UI/REST adapter and observed model/image provenance. Frozen MSW runner is available for synthetic use. |
| S04-10 / #71 | R2 with R5 | Approved collector command, evidence contract, fixture verification and real candidate captures. No collector entry point was found on the baseline or frozen heads inspected. |
| S04-11 / #72 | R3 with R1/R5 | Reviewed command ledger, operations/API handbook, recovery and scoped teardown instructions for the integrated candidate. |
| S04-16 / #77 | R1 with R3 | Approved, immutable and retrievable teacher guide. Verify checksum and tester access before rehearsal and the independent walkthrough. |
| S02-17, S02-18, S02-19 | R2 / R2 / R4 | Pinned clean bootstrap and six-service verification, approved Terraform plans and second no-change apply, then real Swift → Kafka → worker checkpoint. Historical partials do not qualify as final runs. |
| S03-20 / #57 and S03-21 / #58 | R2 / R5 | Approved guest routing, image/flavors, durable storage or recovery plan, k3s bootstrap and pinned Helm releases/secrets/gateway. #136 and #123 are frozen, #120 is reverted. |
| S04-09 / #70 and S04-06 | R4 with R5/R2 | Authorized frozen p95/throughput plan and resource measurements, including S01-18 limits. Frozen #143 is a CPU-model benchmark, and provides no approved final workload targets here. |
| S03-14 | R3 with R5 | Central logs, metrics, tracing and alert evidence. |
| S03-15, S04-14, S04-20 | R5 / R2 / R5 | Terminal notification, genuine prompt appendix, and candidate build/test/deploy plus rollback evidence. |
| S01-15 | R1 | Verify the registration acknowledgement. |

S04-12, S04-17 and S04-19 are post-run dependencies for combined qualification. Review and seal the clean A/B captures first. Those captures enable the final deck, diagram, recording and restore review. Keep those deliverables pending during A/B execution and require their linked evidence before signing the combined report.

## Portable rehearsal inputs

The S04-13 script `docs/demo/ten-minute-script.md` and S04-16 guide `docs/guides/enseignant.md` are local-only, untracked text inputs in the historical S04-13/S04-16 integration worktree. Its recorded Git head does not retrieve either file. The locally reviewed SHA-256 values are `a61562266df3a09f8362c26d470633690ee62f0a8ba8d6ebe07feaf950a964e4` for the script and `9e6f433a1194b8f5f91f88f9cdf551ec09e42ee67e40c8d2ff28efb5a8c48aaf` for the guide. These hashes identify the historical copies.

The portability gate remains open. Before rehearsing the teacher workflow or recording from these inputs, R1 obtains approved immutable retrievable text artifacts for both, records their exact revision or artifact reference and SHA-256, and verifies the retrieved bytes. The workflow operator and independent tester must demonstrate access to the exact copies they will use. Record those references in the command ledger before the live walkthrough. The local schema and fixture verifier tests below can run independently.

## Preflight for both deployments

1. **R1 with R2–R5.** Review the [eleven mandatory test IDs](../../config/release-checklist.json), [attendance rules](../../docs/domain/attendance-rules.md), approved synthetic roster/photos and fixture SHA-256s. Record authorizations, isolated project scope, the candidate SHA and the independent tester. Use only approved synthetic data and least-privilege accounts. Freeze the test set and performance plan before deployment A. Clear the portability gate and pin the exact script, guide, runner, collector and command ledger revisions. Agree with R2/R5 on authorized capture and backup scope, retention and the separate restore context before the source run.
2. **R2 with R5.** Confirm the designated PC, approved disposable base VM, Ubuntu, target CPU, KVM/nested virtualization, RAM/disk headroom, guest flavors, VM network and storage. Use `make preflight` and compare the results to the approved budget. Inspect `infrastructure/versions.toml`, `infrastructure/devstack/revisions.env`, both Terraform provider locks, service dependency locks and the frontend lockfile. Require verified approval for candidate/TBD pins and target-platform digests. Stop on mismatch or missing approval. [Host readiness](../../docs/operations/host-readiness.md) · [Version pins](../../infrastructure/versions.toml)
3. **R2/R5 with R3/R4.** Before allocating resources, review the candidate's exact command ledger with working directories, immutable inputs, scoped context IDs, expected results and reverse teardown commands. The baseline supplies a pinned bootstrap and Terraform/Heat definitions. Approved live Heat, k3s, Helm, migration, failover, collector and clean-host teardown invocations and their target inputs must come from the owning dependencies. Stop before a missing command or approval. Do not infer commands from offline fixtures or substitute Compose, a local adapter or a previously stacked VM.
4. **R1/R2.** In the release candidate verify runner deployment support, collector availability and the teacher guide. An exit 2, mock interception, absent runtime observations, absent required component, missing performance plan or unverified cleanup scope blocks the run. Record the failures and the owner action needed before retry.

### Evidence required for each clean deployment

Apply the [R1 capacity and identity decision](https://github.com/nine11-tech/CIRRUS/issues/37#issuecomment-7885010242)
and [R1 transport decision](https://github.com/nine11-tech/CIRRUS/issues/37#issuecomment-7890781017)
separately to A and B. Keep dated, sanitized records under each run ID. All checks remain pending.

**Before each live run (R2).** Attach the dated VMware crash review result, including findings from the rotated logs and any unresolved blockers. Stop if the result is missing or a blocker remains, regardless of available disk space.

**Immediately before each heavy operation (R2).** Follow the [S01-18 storage capacity rule merged in #170](https://github.com/nine11-tech/CIRRUS/blob/aa6e3ac22fa1a8e92b36d15298d68506d099b8a6/docs/sprints/S01-18-integration-coordination.md#storage-capacity-rule).
Repeat for each rebuild, image upload, snapshot, Kafka, PostgreSQL or model workload and live checkpoint. Read-only work is exempt.

- Record the operation, UTC timestamp, Windows volume backing the VM and snapshots, and physical free bytes. Guest disk space and a previous preflight reading cannot substitute for this measurement.
- Record estimated growth in bytes, the 20 GiB reserve (21,474,836,480 bytes), rollback headroom in bytes and the proceed/stop decision. Justify zero rollback headroom.
- Stop if any input is missing or if physical free bytes are below estimated growth plus the reserve plus rollback headroom.

**After bootstrap (R2/R5).** From the selected runner, record separate results for Keystone and Swift.

1. Before sending credentials, check each approved host directly on TCP port 80, without a client proxy, covering applicable IPv4 and IPv6 addresses. Require TCP connection refusal for every address. Record and fail on any HTTP response, including 403 or a redirect, and on DNS failure, timeout or unreachable endpoints. Never follow redirects or send credentials over HTTP, including synthetic passwords, application credentials or tokens. Record host-side isolation of origins on ports 5000 and 8080 separately.
2. Before authenticating, verify that both configured endpoints use HTTPS. Record each stable hostname, its resolution and matching certificate subject alternative name (SAN). Verify the TLS chain with the approved private CA. Record successful verification and separate rejection results with a wrong CA and a wrong hostname for each service. Stop on any unexpected result.
3. Only after both checks pass, obtain the scoped catalog over verified HTTPS. Confirm its Keystone and Swift URLs match the approved HTTPS endpoints before using them.

**Before the teacher workflow (R2/R3).** Record the following evidence over verified HTTPS. Stop on missing evidence or excess permissions.

- Verify the synthetic teacher's membership in the dedicated synthetic teacher group and the group's direct grant of the literal `teacher` role on the CIRRUS project.
- Record the service-scoped validator application credential's effective access rules and the outcome of each permitted read. Limit it to `GET /v3/auth/tokens`, `GET /v3/users/{subject}/groups` and `GET /v3/projects/{project}/groups/{group}/roles`.
- For each separate uploader, reader, cleanup and validator application credential, record its purpose, scope, `unrestricted: false` and `expires_at` shortly after the approved run window. Exclude secret values and tokens.

## Deployment and verification order

Execute this sequence twice on the same designated PC. Start B only after A's evidence has been preserved and cleanup verified. Both have the same approved candidate, platform, tests, fixture and performance workload. Each starts from a fresh disposable base with a fresh DevStack installation, distinct resource IDs and no inherited Terraform state, Heat stack, Kubernetes datastore, database, broker offsets or Swift data. Record distinct `run_id` and `installation_id`, operator ID, host ID, UTC start/end and clean-start inventory. A pre-DevStack base image may be reused with provenance. Use only the approved fresh base and input fixtures to start B. Keep both runs' evidence and any S04-19 backup outside B's provisioning inputs, context and credentials.

| Step | Lead and procedure | Carry forward only after |
| --- | --- | --- |
| 1. Clean start and DevStack | **R2.** Record clean inventory, host budget, immutable source pins and bootstrap timing. Follow [bootstrap instructions](../../docs/operations/devstack-bootstrap.md) for private inputs, then `make devstack-bootstrap-check` and the documented `make devstack-bootstrap` on the approved VM. | Fresh pinned install. Follow the runner transport, HTTPS and scoped catalog checks above in order. Check Nova inventory and tenant boot, Neutron networking, Glance image access, Swift authorized access and Heat health. Keep only redacted output. |
| 2. Terraform | **R2.** Provision network/image and private Swift containers using separate candidate-documented working directories and fresh state. Follow the documented locked init and validation. Verify the signed dated qcow2 checksum, scope the plans to the new project, review each saved plan before its approved apply and repeat the apply for the no-change check. [Network/image](../../docs/operations/network-image-provisioning.md) · [Swift modules](../../docs/operations/swift-containers.md) · [Historical plan sequence](../../docs/evidence/sprint-2/S02-18-live-terraform-2026-12-06.md) | Redacted plan/apply and no-change evidence, correct private ACLs, network/subnet/security-group settings and Glance properties. Verify approved guest routing and egress before provisioning workloads. State and raw plans stay protected outside the evidence bundle. |
| 3. Heat and Nova | **R2 with R5.** Feed the verified Terraform image, network and security group and the reviewed keypair/flavors to the candidate Heat procedure. Compare stack outputs and events to Nova inventory and boot status. [Heat contract](../../docs/operations/heat-guest-lifecycle.md) | Completed stack, three expected guests on the intended network/image, correct placement and actual guest RAM within budget. |
| 4. Kubernetes and Helm | **R5 with R2/R3.** Bootstrap the approved k3s guest roles. Verify context, Ready nodes, versions, storage and gateway routing. Apply only the reviewed candidate Helm release sequence by digest. Inspect release status, rollout/readiness, pods, services, ingress, persistent volumes and runtime image IDs. | Five healthy services, PostgreSQL, Kafka and gateway. Match the approved digest map for all required workload IDs and any additional candidate images, using runtime platform digests rather than tags. Capture candidate CI and tracked-secret check results. |
| 5. PostgreSQL and Kafka | **R3 / R5.** R3 verifies TLS connection, reviewed schema migration history and role-scoped queries, data durability and replication. Use the migration procedure in the [PostgreSQL runbook](../../docs/operations/postgresql.md). R5 verifies TLS broker/API readiness, quorum, versioned topic/group/DLQ inventory, consumption and lag using the candidate's live probes. | Structured records with Swift references only, no direct cross-service writes, working consumer paths, and readiness observations. Local PostgreSQL and Kafka checks cannot certify these endpoints. [Topic catalogue](../../infrastructure/kafka/topics.json) |
| 6. Security and runtime provenance | **R2/R3/R4/R5.** R2 verifies private Swift, object expiry and expirer, scoped service credentials and anonymous denial for existing objects. R3 checks the teacher grant and validator scope with R2 before testing Keystone module/action authorization. R4 verifies storage encryption and SHA-256 of both loaded model files against the candidate model lock including Hugging Face revisions. R5 checks that gateway, PostgreSQL and Kafka verify peer names and trust chains and refuse plaintext, and records running digests. R1 confirms source SHA and clean candidate checkout. | Save minimal evidence from the [Swift transcript evaluator](../../docs/operations/swift-security-verification.md), [TLS cases](../../scripts/tls/README.md) and [model lock](../../services/recognition/experiments/models.lock.json). A configured pin, a dead endpoint, or arbitrary Swift metadata cannot establish enforcement or runtime provenance. |
| 7. Full workflow and negatives | **R1 with R2–R5.** Run the reviewed S04-07 deployment entry point. Execute all mapped mandatory tests including the scenario below. Capture original runner report, exact export, negative assertions and sanitized traces. | All mandatory tests report pass. Zero skipped/blocked/flaky cases. Byte comparison succeeds. |
| 8. Performance and recovery | **R4 with R5/R3.** Run the frozen workload, capture samples and verify burst behavior. Execute the separately approved S03-23 failover procedure on the disposable candidate or validate its qualifying checkpoint evidence before relying on it. | Both measurements and thresholds available, performance passes, zero lost burst jobs, recovery evidence and limitations recorded. |
| 9. Per-run capture | **R1 / R2 with R5.** The independent tester follows the workflow on one live run. R3 with R5 records the S03-14 correlation and alert observations. R2 runs S04-10 separately for A and B and preserves the original collector output. On the selected demo source run, capture the live recording and preserve the authorized backup before teardown. | The runner and collector succeeded and applicable live evidence is reviewable. Record pending post-run deliverables and preserve the producer records. |
| 10. Teardown | **R5 → R3/R4 → R2.** Follow the reverse dependency order below. Record UTC finish after cleanup verification and seal the capture including the teardown record. | Before B, verify A's cleanup and custody of its preserved artifacts. Begin post-run completion after both teardowns. |

### Teacher scenario and golden CSV

R1 signs in as the synthetic teacher through Keystone, selects the authorized class session and its official synthetic roster snapshot, and uploads the approved synthetic photo. Save the receipt and correlation ID. R2 verifies the exact private Swift object and expiry. R5 follows `photo.stored` to recognition and `recognition.completed` back to attendance on Kafka using v1 envelopes. R4 confirms the worker reads those Swift bytes and uses the pinned models. R3 verifies enrollment/roster comparison, review binding to the result and snapshot/version, and PostgreSQL references and audit. R1 reviews uncertain or unmatched cases, explicitly saves decisions, finalizes with an audited reason and downloads the P/A CSV. R5 verifies the final attendance notification through the approved synthetic delivery sink and its event/status without recording personal addresses. [REST and Kafka contracts](../../contracts/README.md)

R1 runs the following against the actual downloaded bytes using fresh protected run paths. `cmp` must exit 0. Exit 1 is a mismatch and exit greater than 1 indicates a comparison error. Either blocks acceptance. Keep the raw bytes. Preserve line endings, row order, encoding and delimiters.

```sh
git show "${CANDIDATE_SHA}:tests/fixtures/attendance/expected-reviewed.csv" > "$RUN_EVIDENCE/golden.csv" &&
cmp "$RUN_EVIDENCE/golden.csv" "$RUN_EVIDENCE/downloaded.csv" &&
sha256sum "$RUN_EVIDENCE/golden.csv" "$RUN_EVIDENCE/downloaded.csv"
```

Baseline golden SHA-256 is `ce074b3e3154bd018a1f53032d201dabbe3e03cbab3335c62fa89d234cb161d4`. Re-evaluate from the approved candidate Git blob. A screenshot, parsed comparison or configured expected hash alone is insufficient.

### Negative acceptance scenarios

Use the [attendance rules](../../docs/domain/attendance-rules.md), [OpenAPI contracts](../../contracts/README.md) and [Kafka catalogue](../../infrastructure/kafka/topics.json) for exact responses. Capture the attempted operation, actual response and read-only before/after observations. Run state-changing cases only against approved synthetic sessions or explicitly disposable failure-test scope.

| Owner | Check and expected refusal or recovery |
| --- | --- |
| R3 with R1 | Missing, expired/revoked or insufficient Keystone scope and cross-module access deny protected operations including CSV. Caller-supplied resource or actor assertions cannot grant scope. |
| R1 with R3 | Invalid/oversize upload and foreign-session photo are rejected. Same-key retry after a lost receipt resolves to the original job. Same key with different content conflicts. |
| R4 with R3/R1 | Failed or incomplete recognition, malformed result, duplicate detection, and result/snapshot/version mismatch cannot finalize attendance. Verify no partial P/A mutation. |
| R1 with R3 | Premature finalization or export and stale review fail. Verify audit and final state remain correct. A purposely altered P/A export fails byte validation. |
| R2/R4/R5 | Anonymous and wrong-scope Swift reads of known existing objects deny access. Validate expiry and ciphertext round-trip evidence. Plaintext gateway, PostgreSQL and Kafka are refused while the approved TLS probes succeed. |
| R3 with R5 | Under approved scoped failover/retry procedures verify no committed attendance loss or duplicate finalization. Capture recovery times, retries, DLQ and alerts where applicable. |
| R1 with R2/R5 | Drop mandatory evidence, duplicate a run/install identity, change runtime provenance, mismatch CSV or omit measurements in copies of synthetic reports. The existing verifier must block each case. Never edit a producer report to bypass a failure. |

### Performance measurements

R4 and R5 obtain R1's approval of the workload, fixture revisions, concurrency, measurement window and clock boundaries, sample minimum, max p95 milliseconds and min photos per minute before either start. Record UTC approval time in `performance_targets.frozen_at`. Preserve the approval source, immutable plan reference and plan SHA-256 in the checksummed supporting artifact referenced by `issues.S04-18.all-mandatory-tests-and-frozen-targets-passed.artifact`. Register that issue-scoped artifact through the existing `artifacts` inventory with its path, SHA-256 and provenance. Keep approval-source and plan-reference details in the supporting artifact so `performance_targets` retains its strict v1 fields. S04-09 evidence can inform approval. Final values are pending. Use the same plan for both runs and keep per-photo timings, the documented p95 calculation, elapsed time and counts for throughput, peak RAM (MiB), CPU, disk usage/headroom, and errors. Report resource measurements and any cost assumptions separately. S04-15 requires zero workload errors. Record time-ordered Kafka lag, recognition replica count, replica cap, submitted/completed/lost jobs. Require lag to rise, replicas to rise during backlog within the cap, lag to return to zero and no lost jobs. Missing samples, redefined measurement windows, replaced thresholds or unavailable measurements stop acceptance. [Reproduction gate](../../docs/operations/reproduction.md) · [S04-15 verifier](../../scripts/checks/release_acceptance.py)

### Live walkthrough, pre-teardown preservation and teardown

- **R1 and independent tester.** Tester identity must differ from both deployment operators. Give the tester the revisioned runbook and teacher guide with scoped access. Verify the clean-start record, then have the tester follow the guide through upload, job, human review, finalization and export without operator substitution. Capture actual final screens, CSV comparison, timestamps, deviations and limitations, including the physical single PC. Keep the record and screenshot artifacts distinct and scoped to the followed run.
- **R1 with R2/R5.** On the selected demo source run, record the live workflow before stopping traffic and capture the inventory needed for S04-17. Preserve the authorized sanitized recording, screenshots and checkpoint metadata outside resources scheduled for teardown. Tag retained records with the source run ID, candidate commit, UTC capture time and SHA-256.
- **R5 with R2/R3/R4.** Stop test traffic and drain producers and consumers. Before removing workloads or data, take the approved consistent S04-19 snapshot or backup of the chosen demo environment. Verify its transfer, checksum and custody in restricted storage outside the run being torn down. Keep raw backup bytes out of the evidence bundle. Retain an approved reference, source run and candidate, checksum, retention deadline and access owner. Apply approved encryption and access controls. A missing or unverifiable authorized backup blocks demo qualification. Preserve the failure and follow the approved scoped teardown or retention decision.
- **R5.** After authorized preservation, verify the exact context and release inventory, then use the approved Helm removal and Kubernetes cleanup procedure. Keep a reviewed backup/restore plan before removing persistent data.
- **R3/R4 with R2.** Confirm retention and legal holds. Account for synthetic records, approved disposable backups, scoped credentials, model caches and Swift objects, then remove only authorized disposable data. Confirm containers are empty. Preserve evidence and avoid exporting raw data, secrets or state.
- **R2.** After each run, including a failed or interrupted attempt, revoke all four run-window application credentials as soon as their approved use ends. Disable or remove the synthetic teacher's run-window password. Before retiring Keystone, attach sanitized UTC timestamps and confirmation of each action to the teardown record. Missing confirmation blocks cleanup sign-off.
- **R2 with R5.** Remove the exact approved Heat stack and verify deletion of its Nova guests before touching Terraform-owned dependencies. Review saved destroy plans for the two exact owned state inventories. Follow the network/image runbook's scoped Glance unprotection prerequisite, then perform approved Swift and network/image cleanup. Verify residual resources, handles and state according to the approved procedure. Finally retire the disposable DevStack VM using the approved host procedure. Record teardown verification and remaining approved retained artifacts. Stop on an unknown resource, wrong context, nonempty container, retention conflict, absent command or unauthorized delete. Escalate to the owner and preserve the failed run's evidence.

## Two-deployment execution checklist

Both columns are pending. R1 records initials, UTC time and run-scoped evidence alongside each checked item.

| Owner and gate | A | B |
| --- | --- | --- |
| R1/R2/R5 approved candidate, inventory, commands, test set and earlier target freeze | ☐ | ☐ |
| R2 VMware review result, fresh base, distinct installation, clean start and six DevStack services | ☐ | ☐ |
| R2 verified Terraform scope, locks, resource inventory and no-change apply | ☐ | ☐ |
| R2/R5 Heat/Nova matches Terraform, k3s nodes Ready and budget observed | ☐ | ☐ |
| R5 Helm/gateway healthy and target digests; R3/R5 PostgreSQL and Kafka Ready | ☐ | ☐ |
| R2/R3/R4/R5 Swift, port 80 refusal, TLS checks, teacher grant, credential scopes and expiry, encryption and model provenance | ☐ | ☐ |
| R1 all 11 mandatory tests, negatives, byte-exact reviewed golden export | ☐ | ☐ |
| R4/R5/R3 performance, burst, resource use and recovery evidence | ☐ | ☐ |
| R2/R1 separate runner and collector, live brief observations captured, post-run items recorded as pending | ☐ | ☐ |
| R5/R2 per-operation capacity records, pre-teardown preservation as applicable, credential revocation evidence, scoped teardown and sealed capture | ☐ | ☐ |

## Post-run completion

- [ ] R1 verifies the independent walkthrough record, screenshots and limitations from its named live run.
- [ ] R1 leads final architecture for S04-17 with R2/R5 supporting and R2 presenting slide 4. Use both reviewed A/B inventories. #156 renders synthetic architecture only. Final observed architecture remains blocked until a separately reviewed renderer or transformation can represent observed placement, missing components and other deviations. R1 completes S04-12 from the reviewed evidence.
- [ ] R3 leads technical-documentation evidence. R1 leads the recording/report handoff and prepares the final S04-19 video from the recording of the named clean run.
- [ ] R2/R5 verify the approved S04-19 backup in a separate disposable restore context after both clean deployments have finished and teardown has been verified. Confirm the restored demo workflow and preserve its results separately, linked to the source run and candidate. Never use the backup or restored state to seed B or count a restore as a clean installation.
- [ ] R1/R2 append dated, checksummed references to the reviewed deliverables and any outstanding brief evidence. Leave unobserved items pending, including in-person testing until it occurs. Keep the sealed run captures and original producer files intact.

## Final combined release qualification

- [ ] R1 and R2 verify both sealed captures and the linked post-run completion records against every [evidence map](S04-18-evidence-map.json) row. Check distinct run and installation identities, distinct capture bytes, non-overlapping intervals and matching candidate runtime provenance.
- [ ] Populate the existing S04-15 report with the verified per-run observations, checkpoints, S04-19 recording and restore, and S04-20 rollback. Any missing required evidence, including final brief deliverables, blocks qualification.
- [ ] The independent release reviewer validates origin and signs the existing S04-15 trust manifest for the completed report. Require the live verifier to pass before qualifying the combined release.

## Evidence preservation and failure handling

R2 and R5 create separate protected ignored directories for A and B under the release evidence root. Preserve sanitized commands and exit codes, UTC captures, host/software budgets, exact revisions and fixture hashes, clean-start and teardown records, raw runner and collector reports, golden/downloaded export, performance samples, and reviewer evidence. Keep a separate directory for any failed or interrupted attempt. R1 checks the downloaded synthetic CSV and screenshots for minimized content. Exclude credentials, keys, photographs, embeddings, weights, connection secrets, Terraform state and raw Terraform plans.

S04-07 report v1 at #153 uses `schemaVersion`, `startedAt`, `mode`, `fault`, `source`, `csv`, `provenance` and `result`. Preserve the actual future approved deployment report. Runtime SHA/digests must come from observed provenance, not its configured pins. Preserve the S04-10 collector's own output under its owning contract when available. For integration into the S04-15 report, the [evidence map](S04-18-evidence-map.json) points to existing v1 report fields, policy IDs and candidate observations. It is a cross-reference and contains no acceptance results. Paths with `[]` apply to each deployment. Each per-run brief observation points to the corresponding collector capture. For post-run requirements, the evidence map's `post_run_dependencies` are required for final qualification. The final report's brief observations also point to the linked, reviewed completion records. Include the recording and restore proof through the existing `demo` fields. Preserve checksummed completion records alongside the existing referenced artifacts without rewriting the original producer files. The official brief's title and introductory cloud-deployment objective are covered by `deployed-application` and `attendance-workflow`. Artifacts must be referenced through existing report fields, with run-specific files inventoried inside the linked captures as needed.

R5 recomputes SHA-256 over each retained file. Record relative paths, checksums, issue, scope, origin, host and commit in the existing artifact inventory, and preserve a per-run checksum manifest of sanitized supporting files. Keep the two clean-start, runner, and collector capture sets distinct. Do not publish a manifest or attest an observation until the producer record is verified. R1 and the independent reviewer follow the [existing release validator and trust manifest procedure](../../docs/operations/release-acceptance.md#verify-independent-provenance). Offline report validation checks structure, artifact bytes, provenance binding and declared result consistency. Independent review verifies the source and meaning of the observations. The full live release gate also requires S04-19 and S04-20. Any nonzero exit or absent evidence blocks final qualification.

On failure R1 records step, owner, run ID, UTC, exit code, actual result, supporting artifact and the required recovery. Stop before progressing on any discrepancy, unsafe scope, unwitnessed clean start, missing evidence for the current phase, failed mandatory assertion or measurements outside the approved plan. Correct the owning dependency and retain the failed record. Resume only when independent review establishes the clean-start and evidence chain still hold. If a deployment, candidate, test policy or frozen plan changes, run a fresh qualifying pair for the revised release conditions. Never promote a partial report, reuse a run identity or overwrite historical evidence.

## Local synthetic rehearsal

From the isolated repository root, run the mapping tests and existing S04-15 tests. Fixture success is **CHECKLIST TEST PASS** only. The unchanged live verifier rejects fixture origin.

```sh
python3 -m unittest tests.test_s04_18_runbook tests.test_release_acceptance -v
python3 scripts/checks/release_acceptance.py --mode fixture --report tests/fixtures/release-acceptance/complete.json
python3 scripts/checks/release_acceptance.py --mode live --report tests/fixtures/release-acceptance/complete.json
```

The pinned #153 runner can be rehearsed in a separate authorized scratch checkout of that revision with its locked Node/npm and sandboxed Chromium. Its documented `npm run test:acceptance`, `--flip-pa` and `--mode deployment` paths demonstrate fixture pass, deliberate CSV mismatch and blocked live mode respectively. During preliminary preparation no cloud, Terraform, Helm installation or teardown step is authorized.
