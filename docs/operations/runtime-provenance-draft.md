# Runtime provenance collector — draft for peer review

Issue #71. The draft now has a report command for the explicitly indirect
method [accepted on #61](https://github.com/nine11-tech/CIRRUS/issues/61#issuecomment-8237541636).
It has not been run against the designated cluster. Keep S4 changes outside
`dev` while the freeze applies, and do not change frozen X/Y to install this
tool. A separately reviewed tool checkout can inspect a clean deployment
checkout supplied through `--checkout`; the tool must be made available through
the team's agreed handoff before the live run.

## Two distinct commands

`runtime_provenance_observations.py --context NAME` still prints a clearly
labelled diagnostic. Its output has no deployed commit or accepted models
field and must not be supplied to the acceptance runner.

`runtime_provenance_report.py` writes `cirrus.runtime-provenance` JSON with the
#179 fields. It performs these checks before replacing any output:

- a full, clean deployment checkout whose HEAD is the supplied Y;
- the observed `cirrus` Helm release is deployed, with description exactly Y
  or `Y=<full SHA>`, and its revision/namespace UID match the witness record;
- all eleven controller-owned workloads are ready and have stable identities,
  spec image references, digest-bearing image IDs and supported Linux platforms;
- release pins are present, and complete observed live image digests and
  references are retained without filling them from configuration; the gateway
  uses its separate `k3s_reference` for comparison;
- recognition model files are mounted read-only and stable across observations;
  the selected model lock is valid and comparison retains any observed mismatch;
- the current recognition container has the expected worker/factory settings
  and its current-container startup log contains the partition-assignment
  message emitted after the model factory returns;
- the checkout, release, namespace, pods and mounts remain stable through the
  final observation.

The report has an `evidence` section recording limitations, observed release
identity, witness-record SHA-256 and startup-log hashes. Raw logs, credentials,
photos and embeddings are not copied into it. Retain the original witness
record with the evidence: its checksum is over the exact file bytes, including
whitespace and final newline, not reserialized JSON. This tool validates the attestation's shape and its
consistency with observations; it does not authenticate the two people or
independently verify the linked human statement.

**Limits:** current files and startup observations do not prove the exact bytes
in memory. A witnessed installation and Helm description do not independently
prove every byte of the installed chart. The acceptance runner currently reads
the core fields and does not propagate the additional limitations into its
summary, so retain this report and state these limits in the final evidence.
The report does not establish recognition accuracy, workflow/burst success,
encryption or HA.

## Record the actual witnessed installation

The witnessed install must set the release description at installation time:

```sh
helm --kube-context "$CIRRUS_CONTEXT" install cirrus \
  infrastructure/kubernetes/charts/cirrus --namespace cirrus \
  -f "$PRIVATE/values-release.yaml" --timeout 20m \
  --description "Y=$CIRRUS_Y_SHA"
```

Run this from the verified clean Y checkout with the full approved Y SHA.
Without the flag Helm records `Install complete`, which this collector refuses.
An upgrade to repair the description creates a new revision and requires a new
witness record. Do not run an extra installation just to generate evidence.

After the real installation, have the operator and a different witness record
the clean Y checkout, actual namespace UID and Helm revision. Keep the record
outside both checkouts. The following is a **template**, not evidence; replace
every placeholder with an observed value and cite the actual installation
comment on #61:

```json
{
  "schemaVersion": 1,
  "kind": "cirrus.witnessed-install",
  "commitSha": "REPLACE_WITH_FULL_Y_SHA",
  "installationId": "REPLACE_WITH_INSTALLATION_ID",
  "context": "REPLACE_WITH_EXPLICIT_CONTEXT",
  "namespaceUid": "REPLACE_WITH_OBSERVED_NAMESPACE_UID",
  "helmRevision": 1,
  "helmLastDeployed": "REPLACE_WITH_HELM_INFO_LAST_DEPLOYED_EXACTLY_AS_PRINTED",
  "witnessedAt": "REPLACE_WITH_OBSERVED_UTC_TIMESTAMP",
  "operator": "REPLACE_WITH_OPERATOR_LOGIN",
  "witness": "REPLACE_WITH_DIFFERENT_WITNESS_LOGIN",
  "cleanCheckout": true,
  "evidenceReference": "https://github.com/nine11-tech/CIRRUS/issues/61#issuecomment-REPLACE"
}
```

The identifiers permit 1–128 letters, digits, `.`, `_`, `:` and `-`:
`operator` and `witness` are bare GitHub logins, without `@`. The commit is 40
lowercase hexadecimal characters, and `witnessedAt` is UTC ending in `Z`.
`helmLastDeployed` is the exception: copy it character for character,
fraction and offset included, even when it ends in `+00:00` or `+01:00` instead
of `Z`. Helm prints it with the offset of the machine that ran the install.
Record the real revision instead of assuming the template's `1`. A later
release change requires new corresponding witnessed evidence.

The record is bound to the observed installation by value, not by a time
window: Y runs three post-install Jobs one after the other, and a valid install
can take longer than any fixed window. `helmLastDeployed` must equal Helm's
timezone-bearing `info.last_deployed` exactly as Helm prints it, alongside the
revision, namespace UID and Y. Show only that value on a shared screen, because
the full status JSON can contain private values:

```sh
helm --kube-context "$CIRRUS_CONTEXT" status cirrus -n cirrus -o json \
  | python3 -c 'import json,sys; print(json.load(sys.stdin)["info"]["last_deployed"])'
```

`witnessedAt` is recorded separately. With a live witness it is the UTC time the
witness saw the install command return. With a witness who follows on GitHub, as
agreed for #58, it is the UTC time the witness confirmed the posted install
evidence there. Either way it must not be before `last_deployed`, must not be in
the future, and has no upper bound. In the GitHub case the operator supplies
`helmLastDeployed` from the single-value command, and the witness checks it
against the posted output; it is then an operator observation that the witness
attests, part of the human-attestation limitation above, not a value the
witness observed live. `evidenceReference` must be a comment on #61: post the
installation event there, not only on #58, or the collector refuses it.
This is a proposed collector policy for peer review, not independent
authentication of the witness. Record the actual observation time, never adjust
it merely to pass.

The collector also refuses a chart that Helm would render differently from the
verified commit while Git status looks clean: any file under
`infrastructure/kubernetes/charts` that Git ignores, and any tracked file marked
`skip-worktree` or `assume-unchanged` (`git ls-files -v` shows a letter other
than `H`).

## Collect and validate

Run from the separately reviewed tool checkout, with `kubectl` and `helm`
configured for the designated cluster. It needs read access to Nodes,
Namespaces, Deployments, StatefulSets, ReplicaSets and Pods, plus recognition
`pods/exec` and `pods/log` access. `helm status` also needs access to Helm's
release storage, normally namespace Secrets; account for that when reviewing
the operator's RBAC. The collector does not query application Secrets directly
or publish Helm's values/configuration in its report.

Use an operator-owned output directory outside the deployment checkout,
not writable by other accounts:

```sh
python3 -B scripts/checks/runtime_provenance_report.py \
  --context "$CIRRUS_CONTEXT" --checkout "$CIRRUS_Y_CHECKOUT" \
  --commit-sha "$CIRRUS_Y_SHA" --witness-record "$CIRRUS_WITNESS_JSON" \
  --installation-id "$CIRRUS_INSTALLATION_ID" --run-id "$CIRRUS_RUN_ID" \
  --output "$CIRRUS_EVIDENCE_DIR/runtime-provenance-$CIRRUS_RUN_ID.json"
```

Complete, stable wrong image/reference/model values are written as observed,
with mismatch fields in `evidence.observedMismatches`. The runner then returns
`failed` with `image_digest_mismatch`, `image_reference_mismatch` or
`model_checksum_mismatch`. Collector exit 0 means collection succeeded, not
that the deployment matches. Missing, unreadable or unstable observations still
refuse to write and remain blocked. Never copy expected pins into observations.

Known checkout, Helm-description, image-pin, model-lock and installation
refusals have distinct fixed stderr messages. Unexpected errors remain generic;
raw command output and exception details are never printed.

The output is written through a same-directory mode-0600 temporary file,
flushed and fsynced before `os.replace`. Failed observations write no report;
pre-replacement failures leave an existing output unchanged. Output symlinks
are refused. Never silently use an older file after a failed command: check
exit status and the report's collection time. The runner refuses observations
older than 24 hours or from the future.

`migrations` is deliberately omitted: the eleven required running workloads
are collected here, while the runner permits migrations as an optional extra.
Do not claim that completed hook Jobs were observed by this command.

## Requirement-to-field mapping and the complete bundle

The report's `evidence.briefRequirementFields` enumerates every canonical key
in `config/release-checklist.json:brief_requirements`, its brief lines and its
corresponding `deployments[].brief_observations.<key>` field. This is a map,
not a set of fabricated successful observations.

The complete evidence bundle remains the canonical S04-15 schema. Use the
existing verifier rather than treating the runtime report as the entire
bundle:

```sh
python3 -B scripts/checks/release_acceptance.py --mode fixture \
  --report tests/fixtures/release-acceptance/complete.json
```

Collector regression tests accept that complete synthetic bundle and remove
or invalidate every brief observation in turn, requiring rejection. The
existing live mode additionally requires actual artifacts, independent trust
and the two clean deployment bundles supplied by S04-18. A fixture pass does
not qualify a live bundle; unresolved project requirements must stay open.

## Validation boundary

The focused checks exercise synthetic Kubernetes objects, temporary Git
repositories, output failure cases and the reviewed #179 `validateProvenance`
function. They do not establish live RBAC, real Helm shape, actual startup-log
availability or the designated k3s runtime's image values. Those must pass on
the real deployment before this tool can supply checkpoint evidence.

On the 31 December follow-up, 75 focused Python tests passed with the optional
interop test pointed at #179 commit `33524f2`'s actual validator module. That
one pure-validator check used system Node 22.22.2; it is not the pinned
Node 24.21.0 runner/browser acceptance run. Without `CIRRUS_RUNNER_MODULE`,
that interoperability test is explicitly skipped. No full CI or live
Kubernetes/Helm collection is claimed by these results.

The later 31 December follow-up passed 84 focused tests across the observations,
report and release-acceptance modules, including the actual Y validator extracted
from `ae45818cf5fcca7cc5d3bc69c3498864c1ecdc1c` (matching Git blob identity).
The interop cases cover a valid report and observed digest, reference and model
mismatches classified as failed. System Node 22 was used only for this pure
validator check, not browser acceptance. Secret scanning, documentation/link
validation and whitespace checks passed. Remaining review hardening, live
permissions, witness observations and real runner execution are not claimed.

The next local hardening batch passed 63 report/observation tests, including Y
interop, witness-to-Helm time binding, intermediate-only changes, worker startup
overrides, unsafe output locations, selected-model set, replica hash agreement
and the remote file-change guard. This does not claim mutation-testing all
reviewer mutants or live runtime acceptance. The 30-minute window was then
replaced by the `helmLastDeployed` value binding above, after review on #215 and
#58 found that a valid install can take longer.
