# S04-14 — Deployment and Terraform prompt appendix

This report appendix indexes genuine 5 December S02-17 deployment-session
excerpts preserved in the prompt archive published with S02-18 evidence PR #131.
The archive's filename does not make these S02-18 Terraform prompts.
It does not invent a detailed Terraform prompt or
claim to reproduce the complete conversation. S02-18 evidence was merged through
PR #131. Issue #36 was subsequently closed with an
[explicit prompt-provenance deviation](https://github.com/nine11-tech/CIRRUS/issues/36#issuecomment-7853784396),
not recovery of the missing prompts. Final S04-14 acceptance remains pending
review of this appendix and its separately recorded provenance limitations.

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
| P2 | “oki prepare the plan first based on deep search of trusted resources ...” | [S02-17 in-place service work](../evidence/sprint-2/S02-17-live-run-2026-12-05.md#version-and-deployment-boundary), associated with the 5 December deployment-planning session, not next-day Terraform provisioning |
| P3 | “no we should find an easy method to do this without any frech vm or....” | [S02-17 in-place service set](../evidence/sprint-2/S02-17-live-run-2026-12-05.md#service-checks): Swift and Heat were added to the existing VM; no clean-host rebuild is proved |
| P4 | “i restarted the VM so start every thing now and wait unitil the envirment is ready and give me a to do list next tasks” | [S02-17 host readiness](../evidence/sprint-2/S02-17-live-run-2026-12-05.md#host-readiness), following the 5 December 18:23 UTC request, not the 6 December recheck |
| P5 | “check now before starting if everything is ready if not give me the required command to do it” | [S02-17 host readiness](../evidence/sprint-2/S02-17-live-run-2026-12-05.md#host-readiness), following the 5 December 18:29 UTC request; readiness is not a perpetual cloud-health guarantee |
| P6 | “oki start” | [S02-17 disposable tenant boot](../evidence/sprint-2/S02-17-live-run-2026-12-05.md#disposable-tenant-boot): 5 December request at 18:50:16 UTC, boot at 18:53:22 UTC; not authorization evidence for next-day Terraform inputs |

## Terraform image/blob provisioning: what the evidence supports

The actual implementation is committed in the
[private Swift container module](../../infrastructure/terraform/swift-containers/main.tf)
and the [network/image module](../../infrastructure/terraform/network-image/main.tf).
Their locks pin the provider. The execution report identifies the historical
source revision, file hashes, safe inputs and observed resource state; do not
silently substitute the current branch for that recorded execution revision.

The S02-18 live report records the actual operator-command sequence separately from user
prompts: validate and plan, apply the inspected saved plan, then re-apply to
check idempotency. These commands are not presented as text the user typed to
the assistant. **The prompts behind S02-18's 6 December Terraform runs were not
captured in the available committed archive.** The six 5 December excerpts above
do not fill that gap. No Terraform-specific conversational prompt is reconstructed
here as a quotation. Genuine 6 December excerpts need recoverable source records
before they can be added; neither commands nor reconstructed intent substitute
for them. S04-14 AC1 remains incomplete for the Terraform-prompt portion, and
issue #75 remains pending, independently of the technical provisioning results.

For Swift, the report records the approved `cirrus-photos` and
`cirrus-references` containers, private ACLs, anonymous GET denial and a no-change
second apply. Terraform provisioned the containers, not student photo objects.
The initially staged temporary containers and their narrowly scoped cleanup
are disclosed in the [correction record](../evidence/sprint-2/S02-18-live-terraform-2026-12-06.md#correction-and-cleanup-record).

For network/image, the report distinguishes the saved pre-apply plan and
subsequent state observations from historical apply output that was not retained.
It also discloses the shell-dependent image-cache path and the same-context
no-change result. This appendix does not claim a context-independent repeatable
clean deployment. The later
[cache reconciliation accepted through merged #151](https://github.com/nine11-tech/CIRRUS/blob/19830c304dfbb2050e45b2bd49075d8ad36e22e6/docs/evidence/sprint-2/S02-18-cache-reconciliation-2026-12-08.md#executed-safeguards-and-results)
records the 8 December owner-authorized, saved-plan apply of only #134's
cache-path change, preserved resource IDs/checksum and a subsequent no-change
plan. It supersedes the earlier unverified-live-migration statement, but does
not recover the original 6 December prompts or prove a clean-host rebuild.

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
