# S04-14 — Deployment and Terraform prompt appendix

This report appendix indexes genuine user-request excerpts already preserved
with the S02-18 live evidence. It does not invent a detailed Terraform prompt or
claim to reproduce the complete conversation. S02-18 evidence was merged through
PR #131; issue #36 remains open. Final S04-14 acceptance is therefore pending
review of this appendix and the prerequisite's acceptance.

## What was actually asked

The quotations below are copied verbatim from the committed
[prompt provenance archive](../evidence/sprint-2/S02-18-prompt-log-2026-12-06.md).
The archive supplies their recorded timestamps and surrounding limitations.
Short conversational instructions are not relabeled as technical command
prompts. The mapping describes associated work, not proof that each sentence
alone specified or caused every implementation detail.

| ID | Genuine excerpt | Associated committed evidence |
| --- | --- | --- |
| P1 | “yes already swift and heat was absent” | [S02-17 six-service live observations](../evidence/sprint-2/S02-17-live-run-2026-12-05.md); service availability is distinct from the pinned clean-build requirement |
| P2 | “oki prepare the plan first based on deep search of trusted resources ...” | [S02-18 source and execution boundary](../evidence/sprint-2/S02-18-live-terraform-2026-12-06.md#source-and-execution-boundary), including exact Terraform/provider versions and applied-file hashes |
| P3 | “no we should find an easy method to do this without any frech vm or....” | [S02-18 live report](../evidence/sprint-2/S02-18-live-terraform-2026-12-06.md): execution used the existing designated VM; it does not prove a clean-host rebuild |
| P4 | “i restarted the VM so start every thing now and wait unitil the envirment is ready and give me a to do list next tasks” | [S02-18 current read-only recheck](../evidence/sprint-2/S02-18-live-terraform-2026-12-06.md#current-read-only-recheck); observations are dated, not a perpetual health guarantee |
| P5 | “check now before starting if everything is ready if not give me the required command to do it” | [S02-18 validation and apply results](../evidence/sprint-2/S02-18-live-terraform-2026-12-06.md#validation-and-apply-results), distinguishing live, mock and unavailable historical output |
| P6 | “oki start” | [Actual sanitized operator inputs](../evidence/sprint-2/S02-18-live-terraform-2026-12-06.md#sanitized-operator-input-archive) and [live resources](../evidence/sprint-2/S02-18-live-terraform-2026-12-06.md#live-resources); this is authorization context, not a detailed Terraform instruction |

## Terraform image/blob provisioning: what the evidence supports

The actual implementation is committed in the
[private Swift container module](../../infrastructure/terraform/swift-containers/main.tf)
and the [network/image module](../../infrastructure/terraform/network-image/main.tf).
Their locks pin the provider. The execution report identifies the historical
source revision, file hashes, safe inputs and observed resource state; do not
silently substitute the current branch for that recorded execution revision.

The archive records the actual operator-command sequence separately from user
prompts: validate and plan, apply the inspected saved plan, then re-apply to
check idempotency. These commands are not presented as text the user typed to
the assistant. No elaborate Terraform-specific conversational prompt was
captured, so none is reconstructed here as a quotation.

For Swift, the report records the approved `cirrus-photos` and
`cirrus-references` containers, private ACLs, anonymous GET denial and a no-change
second apply. Terraform provisioned the containers, not student photo objects.
The initially staged temporary containers and their narrowly scoped cleanup
are disclosed in the [correction record](../evidence/sprint-2/S02-18-live-terraform-2026-12-06.md#correction-and-cleanup-record).

For network/image, the report distinguishes the saved pre-apply plan and
subsequent state observations from historical apply output that was not retained.
It also discloses the shell-dependent image-cache path and the same-context
no-change result. This appendix does not claim a context-independent repeatable
clean deployment or that proposed follow-up PR #134 has already been applied.

## Provenance and exclusions

- Exact excerpts, operator commands and after-the-fact reconstructed intent are
  different evidence categories. The source archive labels its reconstruction;
  this appendix does not promote it to verbatim history.
- No credentials, private keys, Terraform state, student data, hidden prompts or
  private reasoning are included. Protected runtime files are referenced only
  by their evidence descriptions.
- The [machine-readable live results](../evidence/sprint-2/S02-18-live-results-2026-12-06.json)
  accompany the narrative but do not replace its caveats.
- No end-to-end attendance workflow, three-guest deployment, full pinned
  DevStack rebuild or two clean integration runs is proved by this appendix.
- Subsequent genuine prompts and results should be appended with their actual
  provenance, not backdated or invented to make the report appear complete.
