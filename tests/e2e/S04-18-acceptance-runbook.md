# S04-18 preliminary acceptance runbook

[#79](https://github.com/nine11-tech/CIRRUS/issues/79) is **OPEN**. This procedure is for independent review and synthetic rehearsal. Both final deployments are **NOT RUN**. Execute the live steps only in a separately authorized integration session after all applicable preflight stops clear. R1 owns acceptance. R2 owns OpenStack and infrastructure, R3 owns backend data, application authorization and S03-14 observability with R5 support, R4 owns recognition and biometric privacy, and R5 owns platform, Kafka and QA. [Canonical roadmap](../../roadmap.html#s04-18) · [Official brief](../../docs/source/requirements.docx) · [Brief text](../../docs/source/requirements.txt)

## Verified inputs and evidence status

State on 2026-12-31. [#61](https://github.com/nine11-tech/CIRRUS/issues/61) holds the current candidate and the go/no-go decision; if this file and #61 differ, follow #61. Remote `dev` is `46774458ff345625fbaed593377b250302152126`. Since `69c4380`, the dev commit in X, it has merged #206 (failover rehearsal), #207 (integration evidence handoff), #211 (pin registry check), #216 (image ID store) and #217 (pull-only `--verify`). Y contains none of them. None of this has been seen working on the real host. Record the exact [candidate commits](#candidate-commits-x-and-y) at each go/no-go before run 1 (A) and run 2 (B).

- **[WITH #218]**: carried by the combined pull request [#218](https://github.com/nine11-tech/CIRRUS/pull/218). It is on dev only once #218 merges, and Sprint 4 merges are [frozen on #61](https://github.com/nine11-tech/CIRRUS/issues/61#issuecomment-8237541636) until the Sprint 3 checkpoint evidence is accepted.
- **[NO PR]**: the step depends on work that no open PR contains on this date.
- **[OPEN]**: a decision or an owner is missing. See [open decisions and owners](#open-decisions-and-owners).

| Status | Source | Usable scope |
| --- | --- | --- |
| Merged implementation | dev `4677445` | S04-15 policy, validator and signed manifest protocol (#145). DevStack/Terraform/Heat definitions, [timed bootstrap procedure](../../docs/operations/openstack-reproduction.md#5-install-and-time-the-clean-run), [k3s bootstrap](../../docs/operations/k3s-bootstrap.md), [release chart](../../infrastructure/kubernetes/README.md) with the topics, migrations and database roles Jobs and TLS-only Kafka, [gateway and its certificate](../../infrastructure/kubernetes/gateway/README.md), [Keystone rights and roster administrator](../../services/auth/README.md#keystone-integration), [autoscaling](../../infrastructure/kubernetes/autoscaling/README.md), [teacher-web image](../../infrastructure/docker/teacher-web/README.md), Attendance session, review, finalization and CSV routes with their [start commands](../../services/attendance/README.md) and the frozen roster helper, recognition read API, [encryption-at-rest checks](../../docs/operations/encryption-at-rest.md), Swift transcript evaluator, burst uploader, collector and checker, and local HA rehearsals. On dev and in #218 the seven `cirrus-*` images are still `TBD` in `versions.toml`, so `k8s_render.py --release` rejects them there. Y pins the published digests. |
| Combined PR #218 | [#153](https://github.com/nine11-tech/CIRRUS/pull/153) `dd6f6d5ee7b4` | S04-07 runner and S04-08 checks. Also in X and Y. |
| Combined PR #218 | [#179](https://github.com/nine11-tech/CIRRUS/pull/179) `33524f29b6dc` | [Live deployment mode](../../docs/evidence/sprint-4/S04-07.md#deployment-mode) for the S04-07 runner. Also in X and Y. It has not run against a real deployment, and it still needs observed runtime provenance. |
| Merged implementation | [#206](https://github.com/nine11-tech/CIRRUS/pull/206) `45b448bc5f51` | Preparation for the #60 failover, not a deployable HA profile. Not in Y. |
| Combined PR #218 | [#150](https://github.com/nine11-tech/CIRRUS/pull/150) `6bc4b26e6f41` | Additional S04-15 regression coverage. |
| Combined PR #218 | [#166](https://github.com/nine11-tech/CIRRUS/pull/166) `528495ec67f3` | Tracked S04-13 script and S04-16 teacher guide. Not in Y. |
| Combined PR #218 | [#156](https://github.com/nine11-tech/CIRRUS/pull/156) `e6252a03cc61` | Architecture diagram generated from synthetic inventory. |
| Combined PR #218 | [#157](https://github.com/nine11-tech/CIRRUS/pull/157) `9d5bc5ea26cc` | Preliminary five-speaker deck. |
| Open draft PR | [#155](https://github.com/nine11-tech/CIRRUS/pull/155) `30c5742a01fd` | Hosted web CI. Until it merges, no hosted job runs the `apps/web` tests. |
| Synthetic verification | Existing fixtures and this local rehearsal | Validates report handling, coverage and rejection paths. Fixture origin stays `fixture`. |
| Pending integration | Dependency matrix below | Candidate live run, capture, performance plan freeze and independent review still required. |
| Observed real evidence | S02-17 and S02-18 historical checkpoints | Limited in-place OpenStack checks and scoped Terraform observations. Preserve these records. Zero qualifying S04-18 deployments. |

Historical evidence reuse follows the [S04-15 release runbook](../../docs/operations/release-acceptance.md#reuse-an-earlier-checkpoint). Verify ancestry, exact tracked inputs and effective settings, and obtain the signed artifact-specific review required for changed inputs or Helm image digests. S04-18 runtime evidence is candidate-specific.

## Dependency and blocker matrix

All seven direct dependencies are still open on 2026-12-31. S02-17 (#35), S02-18 (#36) and S02-19 (#37) are closed on historical evidence, and the timed clean rebuild is tracked separately in #164. The additional gates here explain their prerequisites or other evidence needed by the brief and release checklist. Use the [machine-readable evidence map](S04-18-evidence-map.json) for each criterion, brief requirement and mandatory test.

| Dependency or gate | Owner | Required before acceptance |
| --- | --- | --- |
| S03-22 / #59 | R4 with R2/R5 | Real Swift ciphertext/authorized plaintext, PostgreSQL volume encryption, and refusal of plaintext gateway, database and broker connections. Scoped Swift access and retention also need S03-06/S04-04 observations. |
| S03-23 / #60 | R3 with R5 | Approved replication/failover procedure, committed-data comparisons and both recovery timings. Record load balancing and the physical single-host limit. |
| S03-24 / #61 | R4 with R5/R3 | Full reviewed golden export and burst lag/replica/job evidence. Requires S03-10, S03-13 and S03-21. |
| S04-07 / #68 | R1 with R2–R5 | The live UI/REST adapter is in Y and in #218. An authorized run with observed model/image provenance is still required and has not happened. The MSW runner is available for synthetic use. |
| S04-10 / #71 | R2 with R5 | Approved collector command, evidence contract, fixture verification and real candidate captures. Draft [#215](https://github.com/nine11-tech/CIRRUS/pull/215) at `024184d` has `runtime_provenance_report.py`, which writes the `cirrus.runtime-provenance` file from a separately reviewed tool checkout, with `--checkout` pointing at the clean checkout of Y. It is not merged, has not run on a cluster, and its reviews ask for changes before live use. |
| S04-11 / #72 | R3 with R1/R5 | Reviewed command ledger, operations/API handbook, recovery and scoped teardown instructions for the integrated candidate. |
| S04-16 / #77 | R1 with R3 | Approved, immutable and retrievable teacher guide. Verify checksum and tester access before rehearsal and the independent walkthrough. |
| S02-17, S02-18, S02-19 | R2 / R2 / R4 | Pinned clean bootstrap and six-service verification, approved Terraform plans and second no-change apply, then real Swift → Kafka → worker checkpoint. Historical partials do not qualify as final runs. |
| S03-20 / #57 and S03-21 / #58 | R2 / R5 | Approved guest routing, image/flavors, durable storage or recovery plan, k3s bootstrap and pinned Helm releases/secrets/gateway. The bootstrap, chart and gateway are on dev. The [k3s rehearsal](../../docs/evidence/sprint-3/S03-21.md) was local, and none of the five services started in it. The security group rules for the nodes and the gateway are **[NO PR]**: Terraform on dev only creates the SSH rule. |
| S04-09 / #70 and S04-06 | R4 with R5/R2 | Authorized frozen p95/throughput plan and resource measurements, including S01-18 limits. Frozen #143 is a CPU-model benchmark, and provides no approved final workload targets here. |
| S03-14 | R3 with R5 | Central logs, metrics, tracing and alert evidence. |
| S03-15, S04-14, S04-20 | R5 / R2 / R5 | Terminal notification, genuine prompt appendix, and candidate build/test/deploy plus rollback evidence. |
| S01-15 | R1 | Verify the registration acknowledgement. |

S04-12, S04-17 and S04-19 are post-run dependencies for combined qualification. Review and seal the clean A/B captures first. Those captures enable the final deck, diagram, recording and restore review. Keep those deliverables pending during A/B execution and require their linked evidence before signing the combined report.

## Portable rehearsal inputs

The run inputs are the tracked files at `docs/demo/ten-minute-script.md` (S04-13 script) and `docs/guides/enseignant.md` (S04-16 teacher guide). The script is tracked in PR #166 (commit `528495ec67f38d4522e2150df037e9845d8ff848`), which #218 carries with the same bytes. The guide is the corrected copy on `dev` after the merge of #231:

| Run input | SHA-256 |
| --- | --- |
| `docs/demo/ten-minute-script.md` | `403c81c1404edc8188728caf77e478d13b99820b76e6886bcdfba9180d77bcc8` |
| `docs/guides/enseignant.md` | `4cbae0de40a27d57a11ae010af13e0f140e92ab87d5a3ebff308a3a1a94150ed` |

Y does not contain these two files, so a checkout of Y cannot supply them. Take the script from commit `528495ec67f38d4522e2150df037e9845d8ff848`. The teacher guide was corrected after that commit (wrong link, accepted formats, stale PR note and a way to make the synthetic photo), so take it from `dev` at or after the merge of #231, and record that exact `dev` commit. Check both with `sha256sum`. If a file does not match its SHA-256 above, stop.

Both files are immutable retrievable text artifacts at their recorded commits. The portability gate closes when PR #166 merges, on its own or through #218. Tracking a file does not prove that it was used: the workflow operator and independent tester must demonstrate access to the exact copies they will use and record each file's commit and SHA-256 value in the command ledger before the live walkthrough. The local schema and fixture verifier tests below can run independently.

## Run window 4–9 January: prerequisites, go/no-go and timings

Run 1 is A and run 2 is B. Both fall in the 4–9 January window on the designated PC, after the Sprint 3 checkpoint on [#61](https://github.com/nine11-tech/CIRRUS/issues/61). Keep each run's evidence under `.local/release-evidence/<run_id>/`, which Git ignores. Every row below is **pending** on 2026-12-31: neither run has started.

The Sprint 3 checkpoint comes first and is not run 1 or run 2. R4 [decided on 30 December](https://github.com/nine11-tech/CIRRUS/issues/61#issuecomment-8237541636) to target the evening of 31 December. That attempt did not start. R2 reported the infrastructure [NOT READY](https://github.com/nine11-tech/CIRRUS/issues/61#issuecomment-8258418974), and R5 posted a [no-go for the 18:00 install](https://github.com/nine11-tech/CIRRUS/issues/61#issuecomment-8259196257) because of the stalled image pulls tracked in [#57](https://github.com/nine11-tech/CIRRUS/issues/57). Nothing was installed, and Y is unchanged.

- **Date:** the live run happens on the #61 checkpoint date, which R4 sets on [#61](https://github.com/nine11-tech/CIRRUS/issues/61). This runbook names no day and no hour for it. The install starts as soon as R2 hands over the cluster, not at a fixed hour; R5 [accepted this](https://github.com/nine11-tech/CIRRUS/issues/61#issuecomment-8261049684). Read the date and the GO or NO-GO on #61 only. The S03-24 evidence index on dev (#207) still gives an older date.
- If the live prerequisites are missing, the team runs the rehearsal with synthetic data, labelled as synthetic, and records the blocker on #61. That rehearsal is no deployment evidence.
- The 4–9 January window for runs A and B is separate from this checkpoint.

### Sprint 3 checkpoint order on #61

Agreed by [R4](https://github.com/nine11-tech/CIRRUS/issues/61#issuecomment-8239847109) and [R1](https://github.com/nine11-tech/CIRRUS/issues/61#issuecomment-8256600442). Each step starts only when the step before it passed and is posted on #61. If one fails, stop, record it, and do not start the next one.

1. **#57 READY (R2).** Network, cluster access, scoped accounts and the source /32 of the Kali VM as the gateway sees it, posted on [#57](https://github.com/nine11-tech/CIRRUS/issues/57) and #61. The pod rule and both HTTPS probes of the [network section](#network-and-client-position), point 4, come after the install, and must pass before GO.
2. **#58 install and witness record (R5 installs, R1 witnesses).** R5 runs the [install command with the Y description](#install) from the clean checkout of Y. R1 writes the UTC time when the install command ends, then the [witness record](#witness-record).
3. **Release health (R5).** The three Jobs are `Complete`, the restart counts stay the same for 10 minutes, the Kafka restart test passes, the gateway check passes, and the running image digests are posted. R2 posts both CA- and IP-verified HTTPS probes, from the Kali VM and from a general-pool pod.
4. **Runtime provenance (#71).** The collector of draft #215 writes the provenance file. The [provenance check](#check-the-provenance-file-before-go) passes. R5 confirms on #61 the release health and that the runner accepts the file.
5. **GO (R4)** on #61.
6. **Roster (R3).** R3 imports and verifies the [roster](#roster). Never before GO.
7. **Teacher workflow and CSV (R1).** The runner runs on the Kali VM. Then the [golden CSV](#teacher-scenario-and-golden-csv) comparison: `cmp` must exit 0.
8. **Burst (R5).** Only after `cmp` exited 0.

Limits that stay true even if every step passes:

- Recognition stays `not_proven`: the worker marks every face unknown, and every P/A decision is human-made. A pass proves the workflow, not the recognition.
- PostgreSQL has no TLS in Y. R4 [decided](https://github.com/nine11-tech/CIRRUS/issues/61#issuecomment-8237541636) to keep it as an open gap in #59, recorded separately from the workflow and burst results. It is not a stop for this checkpoint.
- The provenance evidence is indirect and does not prove the bytes in memory.
- No step of this checkpoint has run on the real host yet, and nothing has run for A or B.

### Witness record

The collector of draft #215 needs a small `cirrus.witnessed-install` record. Its fields at `024184d` are in the [#215 template](https://github.com/nine11-tech/CIRRUS/blob/024184d1f0ae9be44660a0b5641696394e5a964c/docs/operations/runtime-provenance-draft.md#record-the-actual-witnessed-installation): commit Y, installation ID, context, observed namespace UID and Helm revision, `witnessedAt`, a different `operator` and `witness`, `cleanCheckout: true`, and `evidenceReference`.

- **Who.** R1, the witness, writes it only from values seen on the screen. R5, the operator, checks it. R1 keeps the original bytes outside both checkouts and gives a copy to the collector operator. Never write a password, a token or a Secret value in it.
- **Order.** R5 posts the installation comment on #61 first. `evidenceReference` is the link of that comment.
- **Time.** `witnessedAt` is the UTC time when the install command ended. Write it at that moment. Never change a time to make a check pass.
- **Pending on #215, not decided:** at `024184d` the collector accepts `witnessedAt` only 0 to 30 minutes after Helm `last_deployed`, which is the start of the install. The install can take longer: the three post-install Jobs run one after the other, each with `activeDeadlineSeconds: 900`. [R5](https://github.com/nine11-tech/CIRRUS/pull/215#pullrequestreview-6576067472) and [R4](https://github.com/nine11-tech/CIRRUS/pull/215#pullrequestreview-6576077769) asked to replace the window, for example with a `helmLastDeployed` field copied exactly from Helm. This field is **not** in #215 yet, and the collector refuses a record with an extra field. Use the template of the reviewed collector commit. If the install ends more than 30 minutes after it started, stop and record it on #61.
- **Repair.** A `helm upgrade` makes a new revision. It needs the same `--description` and a new witness record.

### Check the provenance file before GO

The runner reads the provenance file only after its seven inputs are present, and with a valid file it goes on to the TLS probe and the browser. So the runner itself cannot be used before GO. This check calls the runner's own `validateProvenance` with the same workload list, so `ok` means that the runner accepts the file at this moment. Run it from `apps/web` in the clean checkout of Y:

```sh
node --input-type=module -e '
import { readFileSync } from "node:fs";
import { execFileSync } from "node:child_process";
import { configuredPins, validateProvenance } from "./scripts/run-acceptance.mjs";
import { RUNNER_WORKLOADS } from "./scripts/deployment-acceptance.mjs";
let r, step = "release-checklist.json";
try {
  const listed = JSON.parse(readFileSync("../../config/release-checklist.json", "utf8")).required_image_workloads;
  step = "git rev-parse"; const commit = execFileSync("git", ["rev-parse", "--verify", "HEAD"], { encoding: "utf8" }).trim();
  step = "versions.toml pins"; const pins = await configuredPins();
  step = "provenance file"; const document = JSON.parse(readFileSync(process.argv[1], "utf8"));
  step = "validateProvenance"; r = validateProvenance(document, pins, commit,
    { requiredWorkloads: [...new Set([...listed, ...RUNNER_WORKLOADS])] });
} catch (error) {
  // Only the step and the error kind are printed: never error.message, which can quote file content.
  r = { status: "invalid", problems: ["provenance:unreadable", `at=${step}`, `error=${error?.code ?? error?.name ?? "unknown"}`] };
}
if (r.status === "invalid") r = { status: "blocked", reason: "deployment_input_invalid", problems: r.problems };
console.log(r.status, r.reason ?? "", (r.problems ?? r.workloads ?? []).join(" "));
process.exit({ ok: 0, failed: 1 }[r.status] ?? 2);' "<path to provenance.json>"
```

| Exit | Output | Meaning |
| --- | --- | --- |
| 0 | `ok` | The runner accepts the file now |
| 1 | `failed` and the reason, for example `image_digest_mismatch students`, or `provenance_commit_mismatch` | The deployment differs from Y, or the checkout is not the commit in the file. Stop. Never edit the file or a pin |
| 2 | `blocked deployment_input_invalid` and the problems, or `blocked image_pin_missing` | The file is missing, unreadable, malformed, stale or from the future. With `provenance:unreadable`, `at=` names the step that failed and `error=` the error kind, for example `at=provenance file error=ENOENT` or `error=SyntaxError`. The error text itself is never printed, because it can quote file content |

Tested with synthetic files in a clean checkout of Y: right file `ok`; wrong digest `failed image_digest_mismatch`; commit X `failed provenance_commit_mismatch`; stale, unreadable or missing file `blocked`. Not tested on a real deployment.

The runner counts 24 hours from `collectedAt` when it starts. A stale file gives `blocked`, `deployment_input_invalid` (`provenance.collectedAt:stale`), not `failed`. If GO, the roster or the workflow slips past 24 hours, run the collector again with a new file name. The witness record and the release stay the same, so no reinstall is needed. Then run this check again.

### Results: failed or blocked

Never turn one result into another by hand.

- **Exit 1, `failed`** (something was checked and is wrong): `provenance_commit_mismatch`, `model_checksum_mismatch`, `image_digest_mismatch`, `image_reference_mismatch`, `image_reference_missing`, `tls_verification_failed` (for example a wrong CA), `csv_mismatch`, `login_refused`, `teacher_path_failed`, and `runner_error`, which is any exception in the runner.
- **Exit 2, `blocked`** (something could not be checked): `deployment_input_missing`; `deployment_input_invalid`, which also covers a stale provenance file or one from the future, a tag-only image, and a credentials file that is not private; `image_pin_missing`; `service_unreachable` or `ui_unavailable`; `working_tree_dirty`; `certutil_missing`.
- **Collector of draft #215 at `024184d`:** complete, stable wrong values are written with `evidence.observedMismatches`, so the runner answers `failed`. Missing, unready or unstable observations write no file. Record that as a collector refusal with its fixed message. The runner then answers `blocked` `deployment_input_missing`.
- **The teacher credentials file** must belong to the user who runs the runner, give no access to the group or others, and lie outside every Git work tree, so never under `$HOME/cirrus-runner-y`. It is delivered privately.

### Agreed placement for the checkpoint integration

Three nodes, one PostgreSQL and one Kafka broker, without replication. R4 [confirmed it on 24 December](https://github.com/nine11-tech/CIRRUS/issues/61#issuecomment-8048801712), and R1 and R5 agree.

| Node | Size | Runs |
| --- | --- | --- |
| `cirrus-control` (k3s server) | 4 GiB, 2 vCPU | No application pod |
| `cirrus-general` (agent) | 6 GiB, 2 vCPU | PostgreSQL (512 MiB limit), Kafka (1 GiB limit), Auth, Students, Attendance and its finalizer, Notifications, recognition read API, teacher-web, gateway with the floating IP |
| `cirrus-recognition` (agent) | 8 GiB, 4 vCPU | Recognition workers, 1 to 3 |

The memory limits of the general pool add up to 4,160 of 5,120 MiB on dev, and to 4,288 MiB with the finalizer. These are sums, not measurements. Record the real memory of the host, the guests and the pods before claiming headroom. The #162 replicated profile stays a separate #60 rehearsal, with the application workloads stopped.

### Network and client position

[Approved by R4 on 26 December](https://github.com/nine11-tech/CIRRUS/issues/57#issuecomment-8091680491). R2 applies it and posts the results and the exact host rules on #57. R2 [reported it applied](https://github.com/nine11-tech/CIRRUS/issues/57#issuecomment-8265208998) on 31 December, as a report without the raw rule listings. The pod rule and the two HTTPS probes of point 4 are still to do. [R4](https://github.com/nine11-tech/CIRRUS/issues/61#issuecomment-8130821510) changed the client path on 27 December: **there is no client VM.**

1. A new router owned by the CIRRUS project, attached to the external network. The router of `demo` stays unchanged.
2. Temporary forward and SNAT rules on the DevStack host, only for `<CIRRUS router external IP>`, never for the whole external network. Outbound only: DNS to `<DNS resolver>`, NTP, HTTPS, and the TLS ports of Keystone and Swift. Port 80 stays closed. Save the exact rules and their removal commands for the [teardown](#removal).
3. Security groups, default deny (**[NO PR]**): 22/tcp from `<runner IP>/32`; 6443/tcp from the two agents to the server; 10250/tcp and 8472/udp between the three nodes only.
4. The gateway floating IP is on the port of `cirrus-general`. Inbound 443/tcp has exactly **two separate rules**, both only during the run window, and nothing else:
   - **Runner rule:** from `<runner IP>/32`, the source that the gateway actually sees from the Kali VM, measured by R2. NAT can change it, so never take `192.168.204.128` on trust. R2 [measured `192.168.204.128`](https://github.com/nine11-tech/CIRRUS/issues/57#issuecomment-8265208998) on 31 December.
   - **Pod rule:** from the observed source /32 of the general-pool pods, added only as in point 8. Attendance calls Students and Recognition, and the recognition read API calls Attendance, through the floating IP, so without this rule the teacher flow fails.

   **Before GO, both paths must pass their own CA- and IP-verified HTTPS probe** (`Verification: OK`): one from the Kali VM, one from a general-pool pod. One probe never stands in for the other.
5. The runner machine is the agreed Kali VM next to DevStack, eth0 `192.168.204.128` ([R2, 29 December](https://github.com/nine11-tech/CIRRUS/issues/61#issuecomment-8186818678); [R1, 31 December](https://github.com/nine11-tech/CIRRUS/issues/61#issuecomment-8258892397)). It is the only client: teacher's browser, acceptance runner, roster import and burst uploader. The R1 PC is for preparation and witnessing only and gets no gateway rule. A new client VM would leave 12.7% of the host memory free, below the 15% minimum.
6. **Outbound access of the general worker.** R4 [approved it on 29 December](https://github.com/nine11-tech/CIRRUS/issues/57#issuecomment-8182883660): the temporary host rules of point 2 also allow the floating IP /32 of `cirrus-general`, for the same destinations and ports only. R2 posts the exact rules and the observed source first, and removes them at teardown.
7. **Pending check (R2).** Before the run, R2 confirms the source address of the runner and that it reaches the gateway floating IP on 443. **If R2 cannot confirm it, the run is blocked.** Never widen the rule.
8. **Pending test (R2).** Pods also call the gateway (option A on [#61](https://github.com/nine11-tech/CIRRUS/issues/61#issuecomment-8092366136)), probably from another source address. R4 allows one more rule, in this order:
   1. R2 observes the source /32 of the approved general-pool pod.
   2. R2 adds exactly one rule: TCP 443 from this /32.
   3. R2 runs the HTTPS probe from that pod **at once**, with the CA and the IP address verified. It must print `Verification: OK`:

      ```sh
      openssl s_client -connect <floating IP>:443 -CAfile <ca.pem> -verify_return_error -verify_ip <floating IP> </dev/null
      ```

   4. If the probe fails, R2 removes the rule immediately. No other pod, subnet or port 80 rule. Without a working path, creating a session answers 503.

The runner machine must be Linux: the roster helper [needs it](https://github.com/nine11-tech/CIRRUS/issues/61#issuecomment-8164401782). Prepare the Kali VM before the run (R1): the checkout `$HOME/cirrus-runner-y`, clean at exactly `ae45818cf5fcca7cc5d3bc69c3498864c1ecdc1c`, with its dependencies, the pinned Node and Chromium, `certutil` and the frozen inputs, each checked with its checksum. If the system blocks Chromium's sandbox, load an AppArmor profile for it. Check the clock, because TLS dates and the provenance age depend on it. The 56 runner tests must pass **on the VM** with zero skipped. The runs on the R1 PC do not count. Still **[OPEN]**: who types the commands on the VM, and R3's access to it for the roster import.

### Frozen inputs

R1 [froze them on 25 December](https://github.com/nine11-tech/CIRRUS/issues/61#issuecomment-8072750727). R4 [approved the photo](https://github.com/nine11-tech/CIRRUS/issues/61#issuecomment-8073415745).

| Input | SHA-256 |
| --- | --- |
| Photo `generated-two-faces.png`, release `s02-09-fixture-v1` | `f9906307bfa76ba8f8435d9cdbf82881e33585d23e9b6f82c301a8f7e4e49793` |
| Roster `tests/fixtures/attendance/official-roster.json` | `8b20617ff7e4d58ccb31f291f468c02ae05ee1cf380df0bbdbd44c19e4a30ccb` |
| Expected CSV `tests/fixtures/attendance/expected-reviewed.csv` | `ce074b3e3154bd018a1f53032d201dabbe3e03cbab3335c62fa89d234cb161d4` |
| Review plan `review-plan.json` (P/A decisions for the runner), [posted on #61](https://github.com/nine11-tech/CIRRUS/issues/61#issuecomment-8098226295). R4 [refers to it](https://github.com/nine11-tech/CIRRUS/issues/61#issuecomment-8102452975) for the run. R3 [checked it on Y](https://github.com/nine11-tech/CIRRUS/issues/61#issuecomment-8231799314) | `1fe6f4ce84bf541ba5c95501935182f16c9b48350a7227bede04e1a033080214` |

Check them with `sha256sum` on the runner machine. Never edit an input to make a run pass. The model files are pinned in [models.lock.json](../../services/recognition/experiments/models.lock.json).

### Candidate commits X and Y

[Decided by R4 on 26 December](https://github.com/nine11-tech/CIRRUS/issues/61#issuecomment-8102452975). X and Y both exist. Neither has been deployed.

- **Branch:** `integration/s03-checkpoint-2027-01-03`, temporary, now at Y. The S04 merge freeze on dev stays, and #153, #179 and #218 are not merged to dev before the Sprint 3 evidence on #61 is accepted.
- **X** is `4615b4d9f3f5ed326e1953814b56e1bfdbd98e04`, [confirmed by R4](https://github.com/nine11-tech/CIRRUS/issues/61#issuecomment-8182907789). The images are built from it. It is dev `69c4380` plus #179 at `33524f2`, which contains #153 at `dd6f6d5`. Its CI is green.
- **Y** is `ae45818cf5fcca7cc5d3bc69c3498864c1ecdc1c`, [prepared by R5](https://github.com/nine11-tech/CIRRUS/issues/61#issuecomment-8202337740), [checked by R1](https://github.com/nine11-tech/CIRRUS/issues/61#issuecomment-8235181759) and [confirmed by R4](https://github.com/nine11-tech/CIRRUS/issues/61#issuecomment-8237541636). Its only parent is X. It pins the seven published digests and is the commit that is deployed. Between X and Y only these files change: `infrastructure/versions.toml`, `infrastructure/kubernetes/fixtures/values-fixture.yaml` and `infrastructure/kubernetes/values-release.example.yaml`. Nobody pushes to the branch after Y.
- The runner checkout, the chart and `commitSha` in the provenance file all use **Y**.

Check the rule in the checkout of Y. Both commands must exit 0:

```sh
python3 -B scripts/checks/release_values.py --y-diff <X> <Y>
make pins
```

The first one refuses Y if it does not descend from X, or if it changes anything except the three pin files, `.md`, `.json` or `.jsonl` files under `docs/evidence/` and `docs/operations/*.md`. Read the changed documents too. Then check two things that these commands do not check: `current` equals `target` for every pinned image, because the runner compares with `current`, and every `cirrus-*` image comes from `ghcr.io/nine11-tech/`. This must print nothing:

```sh
python3 - <<'EOF'
import tomllib
for name, e in tomllib.load(open("infrastructure/versions.toml", "rb"))["images"].items():
    if e["current"] != e["target"] or (name.startswith("cirrus-") and not e["target"].startswith("ghcr.io/nine11-tech/")):
        print(name, e["current"], e["target"])
EOF
```

Each image carries X in the label `org.opencontainers.image.revision`, and its tag is `git-<first 12 characters of X>`. The label is X, never Y. After the publish, this must print one line, `7 <X>`:

```sh
for ref in $(sed -n 's/^current = "\(ghcr.io\/nine11-tech\/cirrus-[^"]*\)"$/\1/p' infrastructure/versions.toml); do
  docker pull -q "$ref" >/dev/null && docker image inspect -f '{{index .Config.Labels "org.opencontainers.image.revision"}}' "$ref"
done | sort | uniq -c
```

The runner checks that its own commit equals `commitSha`. It does not check what changed between X and Y. The deployment mode also compares every running image with its pin in `versions.toml`:

- The provenance file must list eleven workloads: `auth`, `students`, `attendance`, `attendance-finalizer`, `notifications`, `recognition`, `recognition-api`, `teacher-web`, `postgresql`, `kafka` and `gateway`.
- `image_digest_mismatch` (exit 1): a running image is not the pinned one. Stop and find out why. Never edit the provenance file or the pin.
- Each entry needs `reference`, the image copied from the pod **spec** (`spec.containers[].image`; for `migrations`, from its Job). It must equal the pin in `versions.toml` in repository, tag and digest. `image_reference_mismatch` (exit 1): the pod was started from another reference. `image_reference_missing` (exit 1): the collector did not write the field.
- For `gateway`, k3s deploys Traefik itself. Its `reference` must be `k3s_reference` in `versions.toml`: `rancher/mirrored-library-traefik:3.7.15`. The digest must still equal the `traefik` pin.
- `image_pin_missing` (exit 2): a pin is missing, `not built` or a placeholder. The checkout is not Y.
- Each `image` is the `imageID` and must be `<repository>@<digest>` with the same digest as `digest`. Its repository is not compared, because containerd may show another name. A tag alone or a bare image ID stops the runner with `deployment_input_invalid` (exit 2).
- The pin is the index digest. The collector copies the digest from the pod's `imageID` and never from `versions.toml`. An image pulled by platform digest or imported from a tar file shows another value and fails. Pull the pinned reference on the node, restart the pod and collect again.
- `teacher-web` is compared too, and Y pins it like the five services.

The label gives X, so it cannot fill `commitSha`, which is Y. For #71, R4 [accepts indirect evidence](https://github.com/nine11-tech/CIRRUS/issues/61#issuecomment-8237541636) for this checkpoint: a witnessed clean checkout of Y, Y in the Helm release description, the model hashes from the running pod and the worker's startup log. State the limit next to it: this does not prove the bytes in memory. None of this evidence has been collected yet. The runner still needs a valid provenance file. Draft [#215](https://github.com/nine11-tech/CIRRUS/pull/215) writes it from the [witness record](#witness-record) and the running cluster. Nobody writes digests into it by hand. #215 is not merged and has not run on a cluster.

### Open decisions and owners

R1 proposed names on [#61](https://github.com/nine11-tech/CIRRUS/issues/61#issuecomment-8097841236) on 26 December. **A proposed name is not an owner.** R4 answered the open questions on [27 December](https://github.com/nine11-tech/CIRRUS/issues/61#issuecomment-8130821510).

| Still open | State |
| --- | --- |
| **[OPEN]** Source address of the runner machine, and proof that it reaches the floating IP on 443 | R2 [gave the address of the Kali VM](https://github.com/nine11-tech/CIRRUS/issues/61#issuecomment-8186818678) on 29 December. R1 [asked R2](https://github.com/nine11-tech/CIRRUS/issues/61#issuecomment-8258892397) on 31 December to confirm the VM and its free disk and to measure the source that the gateway sees. Not answered yet. The run is blocked without it |
| **[OPEN]** Who types the commands on the Kali VM, and R3's access to it for the roster | R1 [asked R2](https://github.com/nine11-tech/CIRRUS/issues/61#issuecomment-8258892397): R1 through a private remote access, or R2 while R1 watches |
| **[OPEN]** Service, validation and roster administrator accounts in the CIRRUS project | The project is `alt_demo`, ID `b5becbbcfc094ebebb5fac111a92bf65` ([R2](https://github.com/nine11-tech/CIRRUS/issues/61#issuecomment-8186818678)). R2 has not confirmed that the accounts exist |
| **[OPEN]** Fresh reading of the free host memory | R2 [measured the Kali VM](https://github.com/nine11-tech/CIRRUS/issues/61#issuecomment-8186818678), not the host. R5 [still needs the host reading](https://github.com/nine11-tech/CIRRUS/issues/61#issuecomment-8235630246) |
| **[OPEN]** Date of the live test | The #61 checkpoint date, set by R4 on #61. The install starts as soon as the cluster is handed over; R5 [accepted](https://github.com/nine11-tech/CIRRUS/issues/61#issuecomment-8261049684) |

| Settled by 30 December | Decision or owner | Still to do |
| --- | --- | --- |
| Candidate commit | [R4](https://github.com/nine11-tech/CIRRUS/issues/61#issuecomment-8237541636): Y `ae45818`. The integration branch is at Y | Deploy from a clean full clone of it |
| Seven `cirrus-*` images | [R4](https://github.com/nine11-tech/CIRRUS/issues/61#issuecomment-8198091742) published them as public GHCR packages. R5 [rebuilt them from X](https://github.com/nine11-tech/CIRRUS/issues/61#issuecomment-8201506179) with the same amd64 digests; arm64 was not rebuilt independently. No pull secret needed | Check every pin on the designated PC with `k3s crictl inspecti` |
| Teacher-web project ID | R5 [confirmed](https://github.com/nine11-tech/CIRRUS/issues/61#issuecomment-8237719442) that the published image was built with the ID above | Use the same ID in the release values |
| Swift retention | [R4](https://github.com/nine11-tech/CIRRUS/issues/61#issuecomment-8237541636): `CIRRUS_SWIFT_RETENTION_SECONDS=86400`, for synthetic checkpoint uploads only | Set it in the private values. Production retention needs institutional approval |
| PostgreSQL TLS | [R4](https://github.com/nine11-tech/CIRRUS/issues/61#issuecomment-8237541636): stays an open gap in #59. PostgreSQL in Y [has no TLS](https://github.com/nine11-tech/CIRRUS/issues/61#issuecomment-8235630246) | Record it separately from the workflow and burst results |
| Similarity threshold | [R4](https://github.com/nine11-tech/CIRRUS/issues/61#issuecomment-8102452975): `0.5`. It is not calibrated and it never decides attendance: the teacher enters and confirms every P/A | Set in the values template |
| Extra 443 rule for pods | [R4](https://github.com/nine11-tech/CIRRUS/issues/61#issuecomment-8130821510): one /32, then the HTTPS probe at once, and removal if it fails | R2 observes the source, adds the rule and tests |
| Roster import | [R3 accepted](https://github.com/nine11-tech/CIRRUS/issues/61#issuecomment-8161593908), on the Kali VM, after GO | R2 gives access to the VM |
| Client path | [R4](https://github.com/nine11-tech/CIRRUS/issues/61#issuecomment-8130821510): no new client VM. The Kali VM is the browser, roster-import and burst client | R2 confirms its address and the path |
| Files that change in Y | [R4](https://github.com/nine11-tech/CIRRUS/issues/61#issuecomment-8130821510): the three pin files and evidence or runbook documentation | Done: only the three pin files changed |
| End of the run window | [R4](https://github.com/nine11-tech/CIRRUS/issues/61#issuecomment-8130821510): `2027-01-09T23:59:59Z` | Pass it as `--valid-until` |
| Kafka CA and broker certificate | [R5 accepted](https://github.com/nine11-tech/CIRRUS/issues/61#issuecomment-8098936393) | Tools on dev (#209) |
| Secrets and ConfigMaps of the [install](#install) | [R5 accepted](https://github.com/nine11-tech/CIRRUS/issues/61#issuecomment-8098936393). R2 gives the Keystone and Swift values privately | Tools on dev (#209) |
| `cirrus-module-scopes` and `cirrus-service-identities` | [R5 accepted](https://github.com/nine11-tech/CIRRUS/issues/61#issuecomment-8098936393). R2 gives the IDs | Tools on dev (#209) |
| The real values file | [R5 accepted](https://github.com/nine11-tech/CIRRUS/issues/61#issuecomment-8098936393). It stays off GitHub | Template and check on dev (#209) |
| Burst: operator, teacher token, sessions, copy of `uploads.json` and the CSV to the collector | [R5 accepted](https://github.com/nine11-tech/CIRRUS/issues/61#issuecomment-8098936393) for the checkpoint | Not rehearsed or timed |

The #209 tools have run offline and in a [local k3s rehearsal](https://github.com/nine11-tech/CIRRUS/issues/58#issuecomment-8124863284), with synthetic values. They have not run on the real host.

### Prerequisites by owner

| Owner | Prerequisite for both runs | State on 2026-12-31 |
| --- | --- | --- |
| R1 | Pinned [X and Y](#candidate-commits-x-and-y) that contain every code item below. Approved script and guide bytes. Named independent tester who is not an operator. Frozen performance plan signed with R4/R5. | X and Y are confirmed. Script and guide **[WITH #218]**. Plan in S04-09 / #70. |
| R1 | S04-07 runner with a live deployment mode. | In Y, and **[WITH #218]** for dev. Not run against a deployment. |
| R2 | On the host: teacher group and user, `attendance-service` and `recognition-service` users, validation user, and the [Keystone policy change](../../services/auth/README.md#keystone-policy-for-the-two-group-lookups). Without the policy change every teacher request ends in 503. `cirrus-admin` role, group and user for the [roster](#roster). Project and user IDs sent privately. | Code on dev (#191, #204). Host setup [asked on #61](https://github.com/nine11-tech/CIRRUS/issues/61#issuecomment-8097727807), not confirmed. |
| R2 | [Network](#network-and-client-position) with its security group rules. Heat create/delete and Terraform destroy commands (S03-20 / #57). S04-10 collector (#71): the runner does not start without its provenance file. | Heat syntax on dev (#201). Draft #215 writes the provenance file; reviews ask for changes before live use. **[NO PR]** for the rest |
| R3 | Attendance and finalizer factories, runtime, roster helper and the twelve migrations. Confirmation that the frozen roster will be loaded. The retention worker accepts only its own synthetic object names. | Code on dev (#202). R3 [checked the three frozen files on Y](https://github.com/nine11-tech/CIRRUS/issues/61#issuecomment-8231799314) and [waits for the GO](https://github.com/nine11-tech/CIRRUS/issues/61#issuecomment-8237823358) before the import. |
| R3 | S04-11 command ledger (#72) and the S03-23 failover procedure (#60). | **[NO PR]** for the ledger. #206 on dev prepares the failover. |
| R4 | Identity matching in the real worker, tested on a labelled synthetic image. A saved result replayed after a crash. For this checkpoint the team uses [manual P/A decisions](https://github.com/nine11-tech/CIRRUS/issues/61#issuecomment-8073415745) instead of matching. | **[NO PR]** |
| R5 | Attendance and its finalizer in the chart. | On dev (#205). |
| R5 | Published and pinned `cirrus-*` images. | [Published by R4](https://github.com/nine11-tech/CIRRUS/issues/61#issuecomment-8198091742) and pinned in Y. On dev and in #218 they are still `TBD`. |
| R5 | Kafka certificate, Secrets, identity files, values file and their checks. | Tools on dev (#209). The real values do not exist yet. |
| R5 | Kafka data that survives a broker restart. | On dev (#210). Not seen on the real host. |
| R5 | Gateway certificate for the exact floating IP. | Script on dev (#200). R2 [reserved the floating IP](https://github.com/nine11-tech/CIRRUS/issues/61#issuecomment-8186818678), not attached on 29 December. The certificate is not issued yet. |

### Go/no-go before each run

For the Sprint 3 checkpoint, follow the [order on #61](#sprint-3-checkpoint-order-on-61): there the GO comes after the install, the witness record and the provenance check, and before the roster. For runs A and B, R1 records the following check in `<run_id>/preflight/go-no-go.md` with names and UTC time. The run starts only when every line is yes. Run 2 also requires the sealed run 1 capture and its verified teardown.

1. X and Y are recorded and the [X/Y checks](#candidate-commits-x-and-y) pass. Every [NO PR] item above that is code is closed by a reviewed change in the candidate. `make validate` and `make test` pass on Y.
2. In the checkout of Y, `make release-values-check VALUES=<approved values>` exits 0, so no pending value and no image placeholder remains.
3. The S04-11 ledger names an approved command for every phase in the timing table, teardown included.
4. R2 has attached the VMware crash review and the storage capacity reading. A fresh base is available.
5. The tester, the guide bytes and the frozen plan are pinned.
6. No **[OPEN]** item above is left.
7. The candidate contains the deployment mode of the runner (Y does), and its runner tests pass on the runner machine with zero skipped (they need `certutil` and Chromium). The runner has a valid provenance file from the deployment. If not, record **NO-GO for acceptance**. The session may then continue only as an integration rehearsal labelled as such.

Before phase 8, also check: R2 confirmed the path from the runner machine, the pod probe passed, the [Kafka restart test](#install) passed, the gateway certificate verifies from the runner machine, the teacher can sign in, the [roster](#roster) is verified, and the provenance file is less than 24 hours old.

For the checkpoint, R1 [proposed](https://github.com/nine11-tech/CIRRUS/issues/61#issuecomment-8097841236) not to start if the deployed commit, the pod path, the certificate, the teacher login or the roster is not ready, and R5 [agreed](https://github.com/nine11-tech/CIRRUS/issues/61#issuecomment-8098936393). R4 [decided](https://github.com/nine11-tech/CIRRUS/issues/61#issuecomment-8237541636) the synthetic fallback. The 31 December attempt did not start; the next date is the #61 checkpoint date, see above. R5 [listed what is still needed](https://github.com/nine11-tech/CIRRUS/issues/61#issuecomment-8237719442) before the run.

Record the decision as GO, rehearsal-only or NO-GO. Never relabel a rehearsal as an acceptance run afterwards.

### Clean teardown, redeploy, then acceptance

Before run 1, tear down the previous integration environment. Before run 2, tear down run 1. Start the redeploy only after the clean inventory is verified. Record start and end UTC for each phase in `<run_id>/timings.csv`. Also derive the redeploy total (phases 2–7) and the acceptance total (phases 8–10).

| Phase | Lead | Procedure | Run 1 start / end | Run 2 start / end |
| --- | --- | --- | --- | --- |
| 1. Teardown of previous environment, verified clean | R5 → R3/R4 → R2 | [Removal order](#removal), then the teardown section below. **[NO PR]** for Heat removal. | ____ / ____ | ____ / ____ |
| 2. Fresh base and DevStack | R2 | `time -p make devstack-bootstrap` per the [timed procedure](../../docs/operations/openstack-reproduction.md#5-install-and-time-the-clean-run), then the six-service check | ____ / ____ | ____ / ____ |
| 3. Terraform with no-change apply | R2 | Step 2 below | ____ / ____ | ____ / ____ |
| 4. Heat, Nova guests and [network](#network-and-client-position) | R2/R5 | Step 3 below. **[NO PR]** for the live stack command and the security group rules. | ____ / ____ | ____ / ____ |
| 5. k3s nodes Ready | R5/R2 | [k3s bootstrap](../../docs/operations/k3s-bootstrap.md) | ____ / ____ | ____ / ____ |
| 6. Release images, Helm release, Jobs, gateway and autoscaling | R5/R3 | [Install order](#install) and steps 4–5 below. | ____ / ____ | ____ / ____ |
| 7. Security and provenance checks, GO, then the [roster](#roster) | R2–R5 | Step 6 below. R3 imports the roster only after GO. | ____ / ____ | ____ / ____ |
| 8. Teacher workflow, mandatory tests and negatives | R1 | Step 7 below, with the runner in Y | ____ / ____ | ____ / ____ |
| 9. Performance and burst | R4/R5 | Step 8 below. R5 operates the burst. | ____ / ____ | ____ / ____ |
| 10. Collector, walkthrough, recording and backup | R1/R2 | Step 9 below. Collector: draft #215, not merged. | ____ / ____ | ____ / ____ |
| 11. Teardown to verified clean | R5 → R3/R4 → R2 | Step 10 below | ____ / ____ | ____ / ____ |

### Criteria to steps and evidence files

Paths are relative to `.local/release-evidence/<run_id>/` unless they start with `docs/`. "Not provable in these runs" means that a Jan 4–9 run cannot establish the criterion on its own.

| Issue and criterion | Step | Evidence file | Not provable in these runs |
| --- | --- | --- | --- |
| #68 Runner rejects a mismatched P/A export | Local rehearsal `--flip-pa` and the negative CSV case in step 7 | `runner/flip-pa-report.json`, `export/altered-cmp.txt` | The live runner path is in Y but has not run against a deployment. Until then, only the fixture rejection and the manual `cmp` are provable. |
| #68 Report records commit SHA, model checksum and image digests | Step 7 runner, step 6 provenance | `runner/report.json`, `provenance/runtime.json` | Yes until the S04-10 collector (#71, draft #215) gives the observed values from a real run. |
| #69 Keyboard, error and access-control UI scenarios against fixture responses | Local S04-08 checks, not a deployment step | `docs/evidence/sprint-4/S04-08.md` | Yes: the criterion is defined on fixtures. Live negatives in step 7 add evidence but do not replace it. |
| #69 UX bugs tracked with severity and resolution | Walkthrough in step 9 feeds the tracker | `walkthrough/ux-findings.md` | Yes: the runs only report bugs. Their resolution is tracked outside the runs. |
| #76 Checklist tested on complete and incomplete samples | Local synthetic rehearsal below | `docs/evidence/sprint-4/S04-15.md` | Yes: this is a fixture criterion. |
| #76 Checklist blocks release when any S02-17 … S04-20 issue lacks evidence | Final combined qualification, `--mode live` | `../report.json`, `../approval.json`, `../approval.sig` | Yes until S04-19 restore and S04-20 rollback evidence exist. |
| #78 Every box and arrow matches a deployed component or a documented limitation | Inventory from steps 3–6, post-run renderer | `inventory/` | Yes: #156 renders only synthetic input, and no observed renderer is reviewed yet. |
| #78 High-resolution SVG/PNG in report and slides | Post-run completion | `docs/` deliverables | Yes: post-run. |
| #79 Both runs pass 100% of mandatory tests and the frozen performance targets | Steps 7–8 | `runner/report.json`, `export/cmp.txt`, `negatives/`, `performance/samples.csv`, `performance/plan-approval.json` | Yes unless the runner live path, the frozen plan (#70) and identity matching land. Without matching, `recognition-from-swift` can show detection only and every P/A decision is human-made. |
| #79 Two real evidence bundles map each brief requirement and record commit, model and image digests | Step 9 collector, step 6 provenance | `collector/`, `provenance/runtime.json` | Yes until the S04-10 collector (#71, draft #215) is merged and has run on the real deployment. |
| #79 An independent tester follows the runbook and guide, with final screenshots and limitations | Step 9 walkthrough | `walkthrough/record.md`, `walkthrough/screens/` | Provable if the tester and the approved guide bytes are pinned. |
| #80 Video of at most 10 minutes: photo → Swift → recognition → Kafka → PostgreSQL → roster → P/A | Step 9 source recording on the selected run | `recording/reference.json` with SHA-256 | Partly: the source recording can be captured, but the final video is post-run. The recognition leg shows unknowns until identity matching lands. |
| #80 Backup snapshot restores a working demo, recording stored with the report | Pre-teardown backup in step 10, restore after both runs | `backup/reference.json`, restore record | Yes: the restore happens after both runs in a separate context. |

The runs also cannot prove S03-23 replication and failover (#60) on the single PostgreSQL and single Kafka set agreed on #61, nor any recovery from loss of the one host. Record both as limitations.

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
- Create the application credentials of the validation, Attendance and Recognition service users **without access rules**. This was [settled on 25 December](https://github.com/nine11-tech/CIRRUS/issues/61#issuecomment-8050695223) and replaces that part of the [#37 decision](https://github.com/nine11-tech/CIRRUS/issues/37#issuecomment-7885010242). The access rules of the Swift credentials do not change.
- Record that the validation user holds only `service`, and each of the two service users only `worker` (`openstack role assignment list --user <user ID> --effective --names`).
- Record that both group lookups answer 200 for the validation user and 403 for another `service` user.
- For each application credential (Swift uploader, reader and cleanup, validation, Attendance service, Recognition service), record its purpose, scope, `unrestricted: false` and `expires_at` shortly after the approved run window. Exclude secret values and tokens.

## Deployment and verification order

Execute this sequence twice on the same designated PC. Start B only after A's evidence has been preserved and cleanup verified. Both have the same approved candidate, platform, tests, fixture and performance workload. Each starts from a fresh disposable base with a fresh DevStack installation, distinct resource IDs and no inherited Terraform state, Heat stack, Kubernetes datastore, database, broker offsets or Swift data. Record distinct `run_id` and `installation_id`, operator ID, host ID, UTC start/end and clean-start inventory. A pre-DevStack base image may be reused with provenance. Use only the approved fresh base and input fixtures to start B. Keep both runs' evidence and any S04-19 backup outside B's provisioning inputs, context and credentials.

| Step | Lead and procedure | Carry forward only after |
| --- | --- | --- |
| 1. Clean start and DevStack | **R2.** Record clean inventory, host budget, immutable source pins and bootstrap timing. Follow [bootstrap instructions](../../docs/operations/devstack-bootstrap.md) for private inputs, then `make devstack-bootstrap-check` and `time -p make devstack-bootstrap` as in the [timed procedure](../../docs/operations/openstack-reproduction.md#5-install-and-time-the-clean-run) on the approved VM. | Fresh pinned install. Follow the runner transport, HTTPS and scoped catalog checks above in order. Check Nova inventory and tenant boot, Neutron networking, Glance image access, Swift authorized access and Heat health. Keep only redacted output. |
| 2. Terraform | **R2.** Provision network/image and private Swift containers using separate candidate-documented working directories and fresh state. Follow the documented locked init and validation. Verify the signed dated qcow2 checksum, scope the plans to the new project, review each saved plan before its approved apply and repeat the apply for the no-change check. [Network/image](../../docs/operations/network-image-provisioning.md) · [Swift modules](../../docs/operations/swift-containers.md) · [Historical plan sequence](../../docs/evidence/sprint-2/S02-18-live-terraform-2026-12-06.md) | Redacted plan/apply and no-change evidence, correct private ACLs, network/subnet/security-group settings and Glance properties. Verify approved guest routing and egress before provisioning workloads. State and raw plans stay protected outside the evidence bundle. |
| 3. Heat and Nova | **R2 with R5.** **[NO PR]** for the live stack create/delete command (S03-20 / #57). Apply the [network plan](#network-and-client-position) and test it from a disposable guest first. Feed the verified Terraform image, network and security group and the reviewed keypair/flavors to the candidate Heat procedure. Compare stack outputs and events to Nova inventory and boot status. [Heat contract](../../docs/operations/heat-guest-lifecycle.md) | Completed stack, three expected guests on the intended network/image, correct placement and actual guest RAM within budget. |
| 4. Kubernetes and Helm | **R5 with R2/R3.** Bootstrap the approved k3s guest roles and pass the [k3s bootstrap](../../docs/operations/k3s-bootstrap.md) `--health` check. Verify context, Ready nodes, versions and storage. Then follow the [install order](#install). Inspect release status, Jobs, rollout, pods, services, ingress, persistent volumes and runtime image IDs. Only Auth, Students, Attendance, recognition-api and teacher-web have a readiness probe. For the others Ready means only that the container started, so read their logs. | Five healthy services, PostgreSQL, Kafka, teacher-web and gateway. Match the approved digest map for all required workload IDs and any additional candidate images (migrations, teacher-web), using the index digests shown in `imageID` rather than tags. Capture candidate CI and tracked-secret check results. |
| 5. PostgreSQL and Kafka | **R3 / R5.** The `cirrus-migrations` Job applies the twelve migrations in [migrate.py](../../database/migrate.py) order, then `cirrus-database-roles` sets the six roles described in the [chart README](../../infrastructure/kubernetes/README.md): `students_api`, `attendance_api`, `attendance_finalizer`, `notifications_worker`, `recognition_worker` and `recognition_api`. One PostgreSQL and one Kafka broker. `make ha-postgresql` and `make ha-kafka` are local rehearsals only. R3 verifies TLS connection (**[NO PR]**: the chart has no PostgreSQL TLS; for this checkpoint R4 keeps it as an open gap in #59, not a stop), reviewed schema migration history and role-scoped queries, data durability and replication. Use the migration procedure in the [PostgreSQL runbook](../../docs/operations/postgresql.md). R5 verifies TLS broker/API readiness, quorum, versioned topic/group/DLQ inventory, consumption and lag using the candidate's live probes. | Structured records with Swift references only, no direct cross-service writes, working consumer paths, and readiness observations. Local PostgreSQL and Kafka checks cannot certify these endpoints. [Topic catalogue](../../infrastructure/kafka/topics.json) |
| 6. Security and runtime provenance | **R2/R3/R4/R5.** R2 verifies private Swift, object expiry and expirer, scoped service credentials and anonymous denial for existing objects. R3 checks the teacher grant and validator scope with R2 before testing Keystone module/action authorization. R4 verifies storage encryption with the [encryption-at-rest checks](../../docs/operations/encryption-at-rest.md) and SHA-256 of both loaded model files against the candidate model lock including Hugging Face revisions. R5 checks that gateway, PostgreSQL and Kafka verify peer names (Kafka TLS is in the chart, PostgreSQL TLS is **[NO PR]**) and trust chains and refuse plaintext, and records running digests. The S04-10 collector (draft #215) writes the eleven running digests and the eleven pod spec references to the provenance file from the running pods, never from `versions.toml`, and the runner compares both with `versions.toml` at Y. Nobody writes them by hand. R1 confirms the clean checkout of Y. | Save minimal evidence from the [Swift transcript evaluator](../../docs/operations/swift-security-verification.md), [TLS cases](../../scripts/tls/README.md) and [model lock](../../services/recognition/experiments/models.lock.json). A configured pin, a dead endpoint, or arbitrary Swift metadata cannot establish enforcement or runtime provenance. |
| 7. Full workflow and negatives | **R1 with R2–R5.** On the runner machine, run the S04-07 deployment entry point from a clean checkout of Y. Any other commit, X included, stops it with `provenance_commit_mismatch`. A wrong image stops it with `image_digest_mismatch` or `image_reference_mismatch`. Exit 1 is a failed run, exit 2 means that an input, a pin, a service or a tool is missing. A report counts as evidence only with `deploymentEvidence: true`, which also needs the golden CSV. Execute all mapped mandatory tests including the scenario below. Capture original runner report, exact export, negative assertions and sanitized traces. | All mandatory tests report pass. Zero skipped/blocked/flaky cases. Byte comparison succeeds. |
| 8. Performance and recovery | **R4 with R5/R3.** Run the frozen workload, capture samples and verify burst behavior with [burst_collect.py](../../scripts/kubernetes/burst_collect.py), using `--tls-ca /etc/kafka/ca/ca.pem`. The [uploader](../../infrastructure/kubernetes/autoscaling/README.md#collecting-the-capture) runs on the runner machine with `--ca-file`, and the collector runs where `kubectl` works. Copy the reviewed CSV to the collector before the start, and `uploads.json` as soon as the uploader has marked it complete, before the collector's timeout. R5 [operates the burst and makes this copy](https://github.com/nine11-tech/CIRRUS/issues/61#issuecomment-8098936393). It has not been timed. Execute the separately approved S03-23 failover procedure on the disposable candidate or validate its qualifying checkpoint evidence before relying on it. | Both measurements and thresholds available, performance passes, zero lost burst jobs, recovery evidence and limitations recorded. |
| 9. Per-run capture | **R1 / R2 with R5.** The independent tester follows the workflow on one live run. R3 with R5 records the S03-14 correlation and alert observations. R2 runs S04-10 (#71, draft #215) separately for A and B and preserves the original collector output. On the selected demo source run, capture the live recording and preserve the authorized backup before teardown. | The runner and collector succeeded and applicable live evidence is reviewable. Record pending post-run deliverables and preserve the producer records. |
| 10. Teardown | **R5 → R3/R4 → R2.** Follow the reverse dependency order below. Record UTC finish after cleanup verification and seal the capture including the teardown record. | Before B, verify A's cleanup and custody of its preserved artifacts. Begin post-run completion after both teardowns. |

### Kubernetes install and removal order

Based on the plan R5 posted on [#79](https://github.com/nine11-tech/CIRRUS/issues/79) on 2026-12-22, corrected to dev `69c4380`. It has not been run on the real cluster. Run commands from the repository root. Values in `<...>` come from the approved ledger.

The [deploy document](../../docs/operations/checkpoint2-deploy.md) explains each input. This section gives the order and adds what that document lacks: the module and role names, the image check on each node, the restarts to expect, the gateway, the roster and the removal.

Keep every key, password, ID and the values file in one private folder outside the clone. The commands below call it `$PRIVATE` (`mkdir -m 700 "$PRIVATE"`).

#### Install

1. **Cluster.** `k3s_plan.py` sets the pool labels, the recognition taint and `svccontroller.k3s.cattle.io/enablelb=true` when nodes join. Check them. Download the KEDA 2.21.1 release manifest, verify the SHA-256 in [versions.toml](../../infrastructure/versions.toml), pin its images to the digests listed there, then apply it and the Traefik settings. KEDA must be Available before step 3, which creates a KEDA object.

   ```sh
   kubectl get nodes -L cirrus.nine11.tech/pool,svccontroller.k3s.cattle.io/enablelb
   kubectl apply --server-side -f <verified keda-2.21.1.yaml>
   kubectl apply -f infrastructure/kubernetes/gateway/traefik-config.yaml
   ```

2. **Namespace.** `kubectl create namespace cirrus`. The name is fixed.
3. **Inputs (R5).** The chart creates no Secret, no ConfigMap and no `cirrus-keystone` Service.

   Certificates, on the integration host, once R2 has given the exact floating IP. Both last 7 days by default. The run window ends on `2027-01-09T23:59:59Z`, so use 14 days: a certificate issued on the #61 checkpoint date then still covers the end of the run window. The gateway CA accepts only this IP address and refuses host names. The CA keys never leave `$PRIVATE`. [Gateway details](../../infrastructure/kubernetes/gateway/README.md#gateway-certificate-s03-17)

   ```sh
   export CIRRUS_CERT_DAYS=14
   mkdir -m 700 "$PRIVATE/kafka-ca" "$PRIVATE/kafka-out" "$PRIVATE/gateway-ca" "$PRIVATE/gateway-out"
   sh scripts/tls/kafka-cert.sh ca "$PRIVATE/kafka-ca"
   sh scripts/tls/kafka-cert.sh issue "$PRIVATE/kafka-ca" "$PRIVATE/kafka-out"
   sh scripts/tls/gateway-cert.sh ca "$PRIVATE/gateway-ca" "IP:<floating IP>"
   sh scripts/tls/gateway-cert.sh issue "$PRIVATE/gateway-ca" "$PRIVATE/gateway-out" "IP:<floating IP>"
   openssl x509 -in "$PRIVATE/gateway-ca/ca.pem" -noout -fingerprint -sha256
   ```

   Give the gateway `ca.pem` to R1, and the fingerprint through another channel. The CA file must end up on the Kali VM, and R1 compares the fingerprint there, against the copy that the runner uses.

   Module scopes and service map. Write `$PRIVATE/ids.json` with the IDs from R2. The module and the role are always these names, because the frozen roster and the teacher's Keystone role use them:

   ```json
   {"modules":  {"synthetic-module": {"project_id": "<project ID>", "required_role": "teacher"}},
    "services": {"attendance":  {"user_id": "<Attendance service user ID>",  "project_id": "<project ID>"},
                 "recognition": {"user_id": "<Recognition service user ID>", "project_id": "<project ID>"}}}
   ```

   ```sh
   mkdir -m 700 "$PRIVATE/scopes"
   python3 -B scripts/kubernetes/service_scopes.py "$PRIVATE/ids.json" "$PRIVATE/scopes" --students-project <project ID>
   ```

   Secrets and ConfigMaps. `--list` prints each name and key. Put one file per key in `$PRIVATE/input` as the [deploy document](../../docs/operations/checkpoint2-deploy.md) explains, with the files made above. The second command checks everything and creates nothing. With `--valid-until` it refuses every certificate that ends before the end of the run window. Continue only when it passes. Pass `--gateway-ip` to both commands, so that the apply also checks the address.

   ```sh
   python3 -B scripts/kubernetes/deploy_objects.py --list
   python3 -B scripts/kubernetes/deploy_objects.py "$PRIVATE/input" --gateway-ip <floating IP> --valid-until 2027-01-09T23:59:59Z
   python3 -B scripts/kubernetes/deploy_objects.py "$PRIVATE/input" --gateway-ip <floating IP> --valid-until 2027-01-09T23:59:59Z \
     --apply --context <context>
   kubectl --context <context> -n cirrus create service externalname cirrus-keystone --external-name <Keystone host> --tcp=443:443
   kubectl --context <context> -n cirrus apply -f infrastructure/kubernetes/autoscaling/recognition-kafka-triggerauthentication.yaml
   ```

   `<Keystone host>` is a name in the Keystone certificate that the cluster can resolve. The TriggerAuthentication gives KEDA the CA from `cirrus-kafka-ca`.
4. **Images and values (R5).** **Done for X and Y:** R4 published the seven images on 29 December, and Y pins them. Keep this step only for a new candidate. At Y, `publish_service_images.py --verify` asks the registry for `pull,push` and gets 403 without a login; the fix (#217) is on dev, not in Y. For Y, use the pull-only reads posted on #61. In a clean checkout of X, build, publish and pin all seven images. The registry login comes from the environment or `docker login`, never from an argument. The sign-in form of teacher-web is pre-filled with the project ID and stays editable. The chart has no pull secret, so all seven packages are public. Docker needs buildx for amd64 and arm64.

   ```sh
   export VITE_KEYSTONE_PROJECT_ID=<project ID>
   make release-service-images COMMIT=<X> ALSO="migrations teacher-web"
   ```

   The command must end with `PASS: pushed, read back and pinned` (exit 0). It refuses a wrong commit or an existing pin before the push, writes the three pin files (the values template through `make release-values-pin`) and runs `make pins`. If it says that only the template failed, fix the cause, then run `make release-values-pin` and `make pins`. Stop on any other error.

   Commit the pins as Y and run the [X/Y checks](#candidate-commits-x-and-y). When the packages are public, read every digest back without a login:

   ```sh
   python3 -B scripts/build/publish_service_images.py --verify --also migrations --also teacher-web
   ```

   Then, in the checkout of Y, fill the values. The template already sets the threshold to `0.5`, and the chart builds the internal gateway URLs from `gateway.floatingIp`.

   ```sh
   cp infrastructure/kubernetes/values-release.example.yaml "$PRIVATE/values-release.yaml"
   make release-values-check VALUES="$PRIVATE/values-release.yaml"
   ```

   The check refuses a pending value, an image that is not a pin or not the service's own image, and any project other than the one CIRRUS project. If R2 answers that DevStack has a separate service project, this check must change first.

   A fresh DevStack normally gives the project a new ID. To keep the same candidate and digest in run B, the teacher enters run B's project ID in the sign-in form. This has not been tested on two real deployments.
5. **Model volume.** Before the release, create the claim `cirrus-recognition-models` and run the fill Job from the [chart README](../../infrastructure/kubernetes/README.md) with the recognition image of the release. It needs HTTPS to `huggingface.co` once, checks each file against the model lock, and has run only in local containers. Wait until it is complete, then delete the Job.
6. **Release.** First check that each node has the images. The kubelet sees only images pulled through CRI: an image pulled with `ctr` can be invisible to it, and an imported tar file has no digest. On the integration host, in the checkout of Y, write the nine pins of the chart, and copy the file to both agents:

   ```sh
   sed -nE 's/^current = "((ghcr\.io\/nine11-tech\/cirrus-|postgres:|apache\/kafka:|ghcr\.io\/kedacore\/)[^"]*)"$/\1/p' infrastructure/versions.toml > "$PRIVATE/pins.txt"
   python3 -c 'import tomllib; e = tomllib.load(open("infrastructure/versions.toml", "rb"))["images"]["traefik"]; print(e["k3s_reference"] + "@" + e["current"].split("@")[1])' >> "$PRIVATE/pins.txt"
   wc -l < "$PRIVATE/pins.txt"     # must print 13
   ```

   The file holds the nine chart pins, the three KEDA pins and Traefik under the name that k3s uses. Copy it to each node. On `cirrus-general` use the whole file. On `cirrus-recognition` keep only the `cirrus-recognition` line, plus the KEDA and Traefik lines if `kubectl get pods -A -o wide` shows them there. Set `PINS` to the copy on that node. Every line must start with `ok`. If one does not, do not install.

   ```sh
   PINS=<absolute path of pins.txt on this node>
   while read -r ref; do
     sudo k3s crictl pull "$ref" </dev/null >/dev/null
     sudo k3s crictl inspecti -q "$ref" </dev/null >/dev/null 2>&1 && echo "ok $ref" || echo "MISSING $ref"
   done < "$PINS"
   ```

   Then install. Helm creates everything together, then runs the post-install Jobs: `cirrus-kafka-topics` and `cirrus-migrations`, then `cirrus-database-roles`. Do not use `--wait` or `--atomic`: Helm would wait for the services before running the Jobs they need.

   The command is [fixed on #61](https://github.com/nine11-tech/CIRRUS/issues/61#issuecomment-8239758461). It must have `--description` with the full Y. Without it Helm writes `Install complete`, the #215 collector refuses the release, and only a `helm upgrade` revision with a new witness record can repair it. The witness checks the option on the screen before R5 presses Enter, then writes the UTC time when the command ends (see the [witness record](#witness-record)).

   ```sh
   helm --kube-context <context> install cirrus infrastructure/kubernetes/charts/cirrus \
     --namespace cirrus -f "$PRIVATE/values-release.yaml" --timeout 20m \
     --description "Y=ae45818cf5fcca7cc5d3bc69c3498864c1ecdc1c"
   kubectl -n cirrus get jobs,pods,pvc
   kubectl -n cirrus rollout status <each StatefulSet and Deployment>
   ```

   **Restarts in about the first 5 minutes are expected.** Notifications and the Attendance finalizer restart with `password authentication failed` until `cirrus-database-roles` has run. This was seen in the [#58 rehearsal](https://github.com/nine11-tech/CIRRUS/issues/58#issuecomment-8124863284). Do not repair anything while the three Jobs run. When they are `Complete`, note the restart counts. They must stay the same for 10 minutes. If they grow, stop and read the logs.

   **Kafka restart test**, once, before the roster and the run. It compares only the partition folders and `meta.properties`. Kafka rewrites its checkpoint files at each restart, so they prove nothing.

   ```sh
   LIST='cd /var/lib/kafka/kraft && ls -d */ | sort && grep -v "^#" meta.properties'
   kubectl -n cirrus exec cirrus-kafka-0 -- sh -c "$LIST" > "$PRIVATE/kafka-before.txt"
   kubectl -n cirrus delete pod cirrus-kafka-0
   kubectl -n cirrus wait --for=create pod/cirrus-kafka-0 --timeout=2m
   kubectl -n cirrus wait --for=condition=Ready pod/cirrus-kafka-0 --timeout=10m
   kubectl -n cirrus exec cirrus-kafka-0 -- sh -c "$LIST" > "$PRIVATE/kafka-after.txt"
   diff "$PRIVATE/kafka-before.txt" "$PRIVATE/kafka-after.txt" && echo "topics survived the restart"
   ```

   The first list must hold one folder for each partition of the [topic catalogue](../../infrastructure/kafka/topics.json), and the diff must be empty. If not, the run does not start. Kafka clients can restart once more after this test.

7. **Gateway.** The Secret `cirrus-gateway-tls` must exist before the `TLSStore`. Otherwise Traefik serves its default certificate and verified clients refuse it.

   ```sh
   kubectl apply -f infrastructure/kubernetes/gateway/tlsstore.yaml
   kubectl apply -f infrastructure/kubernetes/gateway/middlewares.yaml
   kubectl apply -f infrastructure/kubernetes/gateway/ingress.yaml
   kubectl apply -f infrastructure/kubernetes/gateway/ingressroutes.yaml
   ```

   `ingressroutes.yaml` holds the Recognition reads (`GET`), `POST` and `DELETE /identity/v3/auth/tokens`, and the teacher UI: `GET` and `HEAD` on `/`, `/index.html` and `/assets/<file>`. Other paths answer 404. Attendance accepts a 10 MiB photo plus 64 KiB of multipart data.

   Check from the runner machine. The first command must report `Verification: OK`, the second must fail to connect, and the last must list only port 443. Never skip a certificate check.

   ```sh
   openssl s_client -connect <floating IP>:443 -CAfile <ca.pem> -verify_return_error -verify_ip <floating IP> </dev/null
   curl -m 5 http://<floating IP>/
   kubectl -n kube-system get svc traefik     # where kubectl works
   ```
8. **Autoscaling.** The TriggerAuthentication of step 3 must exist. KEDA reading the lag over TLS has not been run yet.

   ```sh
   kubectl -n cirrus apply -f infrastructure/kubernetes/autoscaling/recognition-scaledobject.yaml
   ```

#### Roster

After the release, the gateway check, the provenance check and the GO of R4 on #61. Never before GO. The helper is on dev (#202). R3 runs it, on the Kali VM. The `cirrus-admin` steps come from the [Auth README](../../services/auth/README.md#roster-administrator) and have not been tried on a real Keystone.

1. **Create and check (R2, cloud administrator).** `cirrus-module-scopes` must already list the module. Keep the shell open for the last step.

   ```sh
   openstack role create cirrus-admin
   GROUP_ID=$(openstack group create --domain <user domain> -f value -c id cirrus-roster-admins)
   openstack role add --group "$GROUP_ID" --project <project ID> cirrus-admin
   USER_ID=$(openstack user create --domain <user domain> --password-prompt -f value -c id cirrus-roster-admin)
   openstack group add user "$GROUP_ID" "$USER_ID"
   openstack role assignment list --role cirrus-admin --names            # one line: the group, on the project
   openstack role assignment list --user "$USER_ID" --effective --names  # only cirrus-admin
   ```

2. **Use (R3, on the runner machine, Linux only).** Get a token with the "Get the token" block of the Auth README, just before the import, and copy it to the runner machine, never on a command line. Each token file must have an absolute path without a symlink, belong to the user who runs the command, have mode 0400 or 0600 and one hard link, and hold at most 16 KiB. Any miss gives the same general message as a service error. The base URL must be exactly the one below. From the checkout of Y:

   ```sh
   export CIRRUS_DATA_MODE=synthetic
   roster() { python3 -B -m scripts.kubernetes.import_demo_roster --base-url https://<floating IP>/api/v1/students \
     --ca-file <ca.pem> --read-token-file <token file> "$@"; }
   roster                                           # new deployment: exit 1, "HTTP 404; no import performed"
   roster --apply --admin-token-file <token file>   # only after this expected 404
   roster                                           # reads only, same snapshot_id
   ```

   The last two runs must print `roster verified: module=synthetic-module version=1 students=6 snapshot_id=<id>` with the same ID. On any other result, stop: no SQL, no other roster, no wider role. An import that stopped halfway cannot be resumed. The run is then no-go until R3 and R5 restore a clean Students database.
3. **Remove (R2), as soon as the roster is verified.** Delete every copy of the token file, then:

   ```sh
   openstack group remove user "$GROUP_ID" "$USER_ID"
   openstack user delete "$USER_ID"
   openstack user list --group "$GROUP_ID"                               # must be empty
   ```

#### Removal

Start only after the preservation steps in the [teardown section](#live-walkthrough-pre-teardown-preservation-and-teardown), and check the `kubectl` context first. A clean redeploy **must delete the PVCs explicitly**: `helm uninstall` keeps them, and the next install would reuse the old database and Kafka log.

```sh
kubectl -n cirrus delete -f infrastructure/kubernetes/autoscaling/recognition-scaledobject.yaml
kubectl -n cirrus delete -f infrastructure/kubernetes/autoscaling/recognition-kafka-triggerauthentication.yaml
kubectl delete -f infrastructure/kubernetes/gateway/ingressroutes.yaml
kubectl delete -f infrastructure/kubernetes/gateway/ingress.yaml
kubectl delete -f infrastructure/kubernetes/gateway/middlewares.yaml
kubectl delete -f infrastructure/kubernetes/gateway/tlsstore.yaml
kubectl -n cirrus delete secret cirrus-gateway-tls
helm uninstall cirrus -n cirrus
kubectl -n cirrus delete job cirrus-kafka-topics cirrus-migrations cirrus-database-roles
kubectl -n cirrus delete configmap cirrus-kafka-topics
kubectl -n cirrus delete pvc data-cirrus-postgres-0 data-cirrus-kafka-0 cirrus-recognition-models
kubectl -n cirrus get pvc
kubectl get pv
```

Continue only when no CIRRUS claim or volume remains. Then delete the other Secrets, the ConfigMaps and the `cirrus-keystone` Service of install step 3, and the namespace. KEDA, the Traefik settings and the node labels go with R2's Heat teardown.

Then remove the platform in this order (R2). The exact host rules and their removal commands are **[OPEN]** until R2 posts them on [#57](https://github.com/nine11-tech/CIRRUS/issues/57#issuecomment-8091680491). Confirm the commands below there before using them. Check the project before each delete.

1. **443 rules and floating IP.** Delete both 443 rules: the one for `<runner IP>/32`, and the one for pods if it was added. Then release the floating IP.

   ```sh
   openstack security group rule list <gateway security group>
   openstack security group rule delete <443 rule ID> <extra 443 rule ID, if any>
   openstack floating ip delete <floating IP>
   ```

2. **Guests.** Delete the Heat stack (**[NO PR]** for the command) and check that its three Nova guests are gone. Also delete the disposable test guest.
3. **Router and other rules.** Delete the node rules (6443, 10250, 8472 and egress), then the CIRRUS router. Do not touch the router of `demo`.

   ```sh
   openstack router remove subnet <CIRRUS router> <CIRRUS subnet>
   openstack router delete <CIRRUS router>
   ```

4. **Host rules (R2, on the DevStack host).** Remove each forward and SNAT rule with the command saved when it was added, and restore any kernel setting changed for it. No rule may still name the router address:

   ```sh
   <removal command of each host rule>
   sudo iptables-save | grep -F '<CIRRUS router external IP>'    # must print nothing; use nft if the rules are there
   ```

5. **Terraform.** Follow the teardown section below for Swift, network and image.
6. **Client side.** On the Kali VM, scan the result folder before anything leaves the VM. Use `scan-secrets.py` from [step 5 of the VM setup on #61](https://github.com/nine11-tech/CIRRUS/issues/61#issuecomment-8259207159). It reads the username, password and project ID from the private credentials file itself, so no secret is typed on the command line, and it also looks for token headers. It prints file names only, never a value:

   ```sh
   cd "$HOME/cirrus-runner-y"
   python3 -B .local/tools/scan-secrets.py "$HOME/cirrus-live-private/teacher.json" "<result folder>"
   ```

   It must print `N files scanned, 0 with a secret` and exit 0. Any `SECRET IN <file>` line, an exit of 1, or `nothing to scan` means: copy nothing, and R2 revokes the password. Then copy only that folder back, never the private folder. Delete the credentials and tokens on the runner machine, and remove the gateway CA from every browser and client there.
7. **Identity and CA.** Revoke the run-window credentials as described below. Delete the group `cirrus-roster-admins` and the role `cirrus-admin`, and remove the validation user from the two Keystone policy rules, if this Keystone is kept. On the integration host, delete the private folder: `rm -rf -- "${PRIVATE:?}"`. It holds both CA keys, the passwords, the credentials and the values file.

Record the UTC time and the check of each step in the teardown record.

#### Where dev differs from the #79 plan

| #79 plan | Dev |
| --- | --- |
| Label the workers by hand, taint optional | `k3s_plan.py` sets the labels and always taints recognition |
| Inputs: database, Swift and recognition DSN Secrets, `cirrus-swift-ca` | Also the Keystone, module scopes, service map, Kafka TLS and gateway TLS Secrets, three more CAs, `cirrus-keystone` and the filled model volume |
| PostgreSQL and Kafka start first | Helm creates all workloads together. The Jobs run afterwards |
| Topic and migration Jobs | Also `cirrus-database-roles`, after the migrations |
| Migrations 003, 004, 005 | `attendance/003`, `students/005`, `attendance/004`, then `notifications/001`, `students/006` |
| Gateway: `middlewares.yaml`, `ingress.yaml` | Also `ingressroutes.yaml`, removed first, and `tlsstore.yaml` after its Secret |
| Autoscaling: ScaledObject only | TriggerAuthentication before it, removed after it |
| No teacher-web | Release build with the Keystone project ID, and the `/` route |
| `helm uninstall` leaves the PVCs | It also leaves the three Jobs, the `cirrus-kafka-topics` ConfigMap and the model volume |

### Teacher scenario and golden CSV

This scenario needs the release images, the Keystone setup on the host, the verified [roster](#roster), and Attendance with its finalizer. The real worker marks every detection unknown, so R1 prepares the P/A decisions by hand ([agreed for the checkpoint](https://github.com/nine11-tech/CIRRUS/issues/61#issuecomment-8073415745)). The runner types them from the review plan. The threshold of `0.5` only affects candidate similarity and never sets P or A. Say all of this in the evidence. A pass with `recognition: not_proven` proves the workflow, not the recognition. R1 signs in as the synthetic teacher through Keystone, selects the authorized class session and its official synthetic roster snapshot, and uploads the approved synthetic photo. Save the receipt and correlation ID. R2 verifies the exact private Swift object and expiry. R5 follows `photo.stored` to recognition and `recognition.completed` back to attendance on Kafka using v1 envelopes. R4 confirms the worker reads those Swift bytes and uses the pinned models. R3 verifies enrollment/roster comparison, review binding to the result and snapshot/version, and PostgreSQL references and audit. R1 reviews uncertain or unmatched cases, explicitly saves decisions, finalizes with an audited reason and downloads the P/A CSV. R5 verifies the final attendance notification through the approved synthetic delivery sink and its event/status without recording personal addresses. [REST and Kafka contracts](../../contracts/README.md)

R1 runs the following against the actual downloaded bytes using fresh protected run paths. `cmp` must exit 0. Exit 1 is a mismatch and exit greater than 1 indicates a comparison error. Either blocks acceptance. Keep the raw bytes. Preserve line endings, row order, encoding and delimiters.

```sh
git show "${CANDIDATE_SHA}:tests/fixtures/attendance/expected-reviewed.csv" > "$RUN_EVIDENCE/golden.csv" &&
cmp "$RUN_EVIDENCE/golden.csv" "$RUN_EVIDENCE/downloaded.csv" &&
sha256sum "$RUN_EVIDENCE/golden.csv" "$RUN_EVIDENCE/downloaded.csv"
```

`CANDIDATE_SHA` is commit Y. Baseline golden SHA-256 is `ce074b3e3154bd018a1f53032d201dabbe3e03cbab3335c62fa89d234cb161d4`. Re-evaluate from the approved candidate Git blob. A screenshot, parsed comparison or configured expected hash alone is insufficient.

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
- **R5.** After authorized preservation, verify the exact context and release inventory, then follow the [removal order](#removal), including the explicit PVC deletion. Keep a reviewed backup/restore plan before removing persistent data.
- **R3/R4 with R2.** Confirm retention and legal holds. Account for synthetic records, approved disposable backups, scoped credentials, model caches and Swift objects, then remove only authorized disposable data. Confirm containers are empty. Preserve evidence and avoid exporting raw data, secrets or state.
- **R2.** After each run, including a failed or interrupted attempt, revoke every run-window application credential (Swift, validation, Attendance and Recognition services) as soon as their approved use ends. Disable or remove the synthetic teacher's run-window password. Before retiring Keystone, attach sanitized UTC timestamps and confirmation of each action to the teardown record. Missing confirmation blocks cleanup sign-off.
- **R2 with R5.** Remove the exact approved Heat stack and verify deletion of its Nova guests before touching Terraform-owned dependencies. Review saved destroy plans for the two exact owned state inventories. Follow the network/image runbook's scoped Glance unprotection prerequisite, then perform approved Swift and network/image cleanup. The floating IP, 443 rules, router and host rules follow the [removal order](#removal). Verify residual resources, handles and state according to the approved procedure. Finally retire the disposable DevStack VM using the approved host procedure. Record teardown verification and remaining approved retained artifacts. Stop on an unknown resource, wrong context, nonempty container, retention conflict, absent command or unauthorized delete. Escalate to the owner and preserve the failed run's evidence.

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

[S04-07 report v1](../../docs/evidence/sprint-4/S04-07.md) uses `schemaVersion`, `startedAt`, `mode`, `fault`, `source`, `csv`, `provenance` and `result`. Preserve the actual future approved deployment report. Runtime SHA/digests must come from observed provenance, not its configured pins. Preserve the S04-10 collector's own output under its owning contract when available. For integration into the S04-15 report, the [evidence map](S04-18-evidence-map.json) points to existing v1 report fields, policy IDs and candidate observations. It is a cross-reference and contains no acceptance results. Paths with `[]` apply to each deployment. Each per-run brief observation points to the corresponding collector capture. For post-run requirements, the evidence map's `post_run_dependencies` are required for final qualification. The final report's brief observations also point to the linked, reviewed completion records. Include the recording and restore proof through the existing `demo` fields. Preserve checksummed completion records alongside the existing referenced artifacts without rewriting the original producer files. The official brief's title and introductory cloud-deployment objective are covered by `deployed-application` and `attendance-workflow`. Artifacts must be referenced through existing report fields, with run-specific files inventoried inside the linked captures as needed.

R5 recomputes SHA-256 over each retained file. Record relative paths, checksums, issue, scope, origin, host and commit in the existing artifact inventory, and preserve a per-run checksum manifest of sanitized supporting files. Keep the two clean-start, runner, and collector capture sets distinct. Do not publish a manifest or attest an observation until the producer record is verified. R1 and the independent reviewer follow the [existing release validator and trust manifest procedure](../../docs/operations/release-acceptance.md#verify-independent-provenance). Offline report validation checks structure, artifact bytes, provenance binding and declared result consistency. Independent review verifies the source and meaning of the observations. The full live release gate also requires S04-19 and S04-20. Any nonzero exit or absent evidence blocks final qualification.

On failure R1 records step, owner, run ID, UTC, exit code, actual result, supporting artifact and the required recovery. Stop before progressing on any discrepancy, unsafe scope, unwitnessed clean start, missing evidence for the current phase, failed mandatory assertion or measurements outside the approved plan. Correct the owning dependency and retain the failed record. Resume only when independent review establishes the clean-start and evidence chain still hold. If a deployment, candidate, test policy or frozen plan changes, run a fresh qualifying pair for the revised release conditions. Never promote a partial report, reuse a run identity or overwrite historical evidence.

## Local synthetic rehearsal

From the isolated repository root, run the mapping tests and existing S04-15 tests. Fixture success is **CHECKLIST TEST PASS** only. The unchanged live verifier rejects fixture origin.

```sh
python3 -m unittest tests.test_s04_18_runbook tests.test_release_acceptance -v
python3 scripts/checks/release_acceptance.py --mode fixture --report tests/fixtures/release-acceptance/complete.json
python3 scripts/checks/release_acceptance.py --mode live --report tests/fixtures/release-acceptance/complete.json
```

The runner in `apps/web` can be rehearsed from this checkout with its locked Node/npm and sandboxed Chromium. `npm run test:acceptance` shows a fixture pass, `--flip-pa` a deliberate CSV mismatch, and `--mode deployment` without its inputs stops with `deployment_input_missing` (exit 2). During preliminary preparation no cloud, Terraform, Helm installation or teardown step is authorized.
