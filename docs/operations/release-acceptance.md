# Single-host release acceptance

S04-15 evaluates the eleven real-integration dependencies and their individual acceptance criteria. The [checklist policy](../../config/release-checklist.json) retains the criteria from the [canonical backlog](../sprints/backlog.json). The [project brief](../source/requirements.docx), [traceability table](../source/traceability.md), and [reproduction gate](reproduction.md) define the observations expected from the final deployment.

## Exercise the checklist

Run from the repository root with Python 3.12 or newer. The live verifier and signed-provenance regression tests also use OpenSSL with Ed25519 support.

```sh
python3 scripts/checks/release_acceptance.py --mode fixture \
  --report tests/fixtures/release-acceptance/complete.json
python3 scripts/checks/release_acceptance.py --mode fixture \
  --report tests/fixtures/release-acceptance/incomplete.json
python3 scripts/checks/release_acceptance.py --mode live \
  --report tests/fixtures/release-acceptance/complete.json
```

The first command exits 0 with **CHECKLIST TEST PASS**. The second exits 1 and lists both the missing issue and the missing check. The third exits 1 at the evidence-origin check. Fixture reports carry inline, checksummed example excerpts. Their checksums demonstrate input validation and have no authority over a deployment.

## Prepare a live evidence bundle

Keep reports and artifacts in a controlled, untracked evidence directory. Use sanitized captures from the designated integration host. Synthetic rosters and input photos are suitable for a live test that actually exercises the deployed services. Report and artifact origins describe where the observations came from. Use `designated-host` for independently verified runtime observations and `fixture` for rehearsals. Follow the [privacy rules](../security/privacy.md) for authorized use, minimized data, and human review. Evidence contains metadata, checksums, and sanitized extracts. Credentials, photographs, embeddings, model weights, and Terraform state belong outside the bundle.

Use the structure of the complete fixture as the version 1 report contract. Set `schema_version` to `1`.

- `release` records the full candidate commit, the designated host ID, the target CPU platform, the model SHA-256s by canonical model ID, and observed OCI image digests by workload. In live mode the verifier reads the candidate's committed model lock. The release and both runtime records must include the lock's selected detector and recognizer with their pinned checksums. Use the selected model IDs, currently `yunet-fp32` and `sface-fp32`. Supply the required workload set plus any additional approved release images. For multi-architecture images, record the runtime digest for the target platform consistently in approvals and captures.
- `issues` contains one entry for each dependency. Each policy check needs an explicit passing status, a specific observation, and an artifact ID. Document how an observation meets its criterion. An artifact can support multiple checks for the same issue when the capture shows all of them.
- `artifacts` contains the path, SHA-256, issue, scope, origin, host, and observed Git commit for each referenced file. Paths are relative to the supplied evidence directory. The verifier reads regular, nonempty files and recomputes their SHA-256. Use scope `issue` for checklist observations, and the clean run ID for run-specific records, screenshots, and demo artifacts. S04-18 through S04-20 artifacts use the exact candidate commit. Make the candidate and applicable history available in the verifier's local Git repository. The verifier checks historical checkpoints against the configuration paths in `checkpoint_inputs` in the policy.
- `helm` records approved and observed image maps for S03-21. `burst` records the reviewed golden export checksum, configured replica cap, ordered lag and replica counts, and observed counts of submitted, completed, and lost jobs. Include the underlying sanitized measurements in the referenced checkpoint artifacts. Set `golden_csv_sha256` to the SHA-256 of the exact candidate's tracked [golden CSV](../../tests/fixtures/attendance/expected-reviewed.csv). Both clean-run exports and the S03-24 export must match it. Live mode reads the tracked Git blob directly, so checkout-local changes cannot supply the expected result.
- Freeze `performance_targets` before either clean run. Record the UTC freeze time, workload name, minimum sample count, p95 limit in milliseconds, and minimum throughput in photos per minute. Retain the original approved plan for the reviewer. For both runs record distinct run and DevStack installation IDs, non-overlapping UTC intervals on the designated host, operator IDs, and separate clean-start, runner, and collector artifacts. Use installation identifiers from the deployment or a stable sanitized representation. Each bundle records the candidate's observed commit, model and image digests, a result for every mandatory functional test, the golden export SHA-256, actual performance, and specific brief observations with explicit observed status. Use the same workload and test policy for both runs. The collector evidence should distinguish observed runtime results from documented constraints and defense deliverable references.
- `walkthrough` records the independent tester, the run they followed, the walkthrough record, final screens, and single-host limitations. `demo` records the accepted run, duration, final video, and working snapshot restore. Screens and recordings need sanitized subject matter.
- `rollback` records when tests gated the deploy, when the candidate was deployed, when the previous images were restored, and when the post-rollback flow passed. Keep the candidate CI, deploy, restore, and workflow observations in the S04-20 artifacts. Record the approved previous image map in `previous_image_digests`, based on the previously deployed release.

### Reuse an earlier checkpoint

An ancestor commit may supply checkpoint evidence when the tracked inputs scoped to that issue have identical Git tree entries at the capture commit and candidate. The comparison includes path names, file modes, and object IDs, including added or removed paths. If the inputs differ, obtain fresh evidence for the candidate or have the independent reviewer explicitly establish compatibility. Review the effective settings, including deployment-time overrides kept outside Git, against the source captures and the candidate.

For a reviewed change, add an entry to the signed manifest's `checkpoint_compatibility` object keyed by the evidence artifact ID. Include `issue`, `evidence_commit`, `candidate_commit`, `artifact_sha256`, `evidence_inputs_sha256`, `candidate_inputs_sha256`, and a nonempty `review` explaining why the change preserves the observation. Compute the two input hashes over the exact output of `git ls-tree -r -z --full-tree <commit> -- <checkpoint paths>` using the issue's paths from the signed policy. The verifier checks the referenced artifact bytes and both snapshots. Approvals apply to the named artifact and exact pair of commits. Stale and unused approvals block qualification.

For S03-21, compare the historical Helm deployment's observed image digest map with the candidate's approved image digest map even when the tracked inputs are identical. A mismatch requires fresh evidence or a compatibility review for the artifact referenced by `running-images-match-approved-release-digests`. Add both `historical_image_digests` and `candidate_image_digests` to that signed review. Supply the full maps, including their workload IDs and `sha256:` digests. A Helm capture at the candidate commit must show the candidate images.

A depth-1 Git checkout can validate evidence captured at the available candidate commit. Historical evidence needs enough local Git history to prove the capture commit's ancestry and read both input snapshots. The verifier blocks if it cannot establish lineage.

## Verify independent provenance

A release reviewer independently checks the sanitized producer records, including the designated host, source and runtime provenance, clean-start records for both installations, frozen performance plan, and previous deployment inventory. Confirm the observable facts behind the checklist observations. The offline verifier checks the submitted bytes and their consistency. Source authenticity depends on the reviewer and protection of the reviewer's key.

Provision the reviewer's Ed25519 public key through the trusted release environment, outside both the submitted report directory and the artifact root. Keep the corresponding private key under reviewer control. In CI, protect both the key configuration and the invocation so evidence submitters cannot substitute their own key. The reviewer signs a separate UTF-8 JSON trust manifest containing exactly:

| Field | Meaning |
| --- | --- |
| `schema_version` | Integer `1`. |
| `purpose` | `cirrus-s04-15-live-evidence`. |
| `report_sha256` | SHA-256 of the exact reviewed report bytes. |
| `checklist_sha256` | SHA-256 of the exact checklist policy used for review. |
| `release` | Independently approved candidate, host, platform, model checksums, and image digests. |
| `performance_targets` | Independently confirmed freeze time and performance plan. |
| `previous_image_digests` | Previously deployed image digests confirmed from the preceding release. |
| `golden_csv_sha256` | SHA-256 of the candidate's exact tracked golden CSV, checked independently against the candidate Git blob. |
| `checkpoint_compatibility` | Artifact-specific reviews for changed historical configuration or Helm image digests. Use an empty object when no exceptions are needed. |

The `release`, `performance_targets`, `previous_image_digests`, and `golden_csv_sha256` values must match the report. To sign the reviewed manifest, the reviewer uses `openssl pkeyutl -sign -rawin -inkey <reviewer-private-key> -in <manifest> -out <signature>` in their controlled environment. Any edit to the report or checklist requires a new review and signature. The signed report digest covers the artifact inventory and recorded checksums. The verifier authenticates the manifest before opening any live artifacts. Use the pre-provisioned public key with the standalone CLI:

```sh
python3 scripts/checks/release_acceptance.py --mode live \
  --report .local/release-evidence/report.json \
  --artifact-root .local/release-evidence \
  --trust-manifest .local/release-evidence/approval.json \
  --trust-signature .local/release-evidence/approval.sig \
  --trusted-public-key "$CIRRUS_RELEASE_REVIEWER_PUBLIC_KEY"
```

The command reads local evidence and prints Markdown with the mode, candidate when parsed, and explicit blocker reasons. It exits **0** for a complete fixture or a qualified live bundle, **1** for blocked evidence, and **2** when the input or verifier cannot be used. Both nonzero exits block release. The fixture success banner is **CHECKLIST TEST PASS**. The live success banner is **LIVE EVIDENCE QUALIFIED**. Authorized maintainers make the release decision separately using the qualified evidence and any applicable institutional approvals.
