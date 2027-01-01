# S04-14 — Deployment and Terraform prompt appendix

This report appendix indexes genuine 5 December S02-17 deployment-session
excerpts preserved in the prompt archive published with S02-18 evidence PR #131.
The archive's filename does not make these S02-18 Terraform prompts.
It does not invent a detailed Terraform prompt or
claim to reproduce the complete conversation. S02-18 evidence was merged through
PR #131. Issue #36 was subsequently closed with an
[explicit prompt-provenance deviation](https://github.com/nine11-tech/CIRRUS/issues/36#issuecomment-7853784396),
not recovery of the missing prompts. On 1 January 2027 the operator reported the inputs
of the 6 December Terraform runs from private local session records. They are quoted in
"Inputs of the 6 December Terraform runs" below, which says which items the committed
evidence confirms. Final S04-14 acceptance remains pending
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
the assistant.

### Inputs of the 6 December Terraform runs (operator-reported, 1 January 2027)

The S02-18 runs (apply at 02:39:50 UTC on 6 December) were driven by one assistant
**goal**: a standing task that the assistant pursues on its own, asking the operator when
it needs something. The operator's local session records of 5 and 6 December contain
these inputs. According to those records, no other operator prompt of those two days
mentions Terraform. The search of 18 December (#36) looked for a Terraform prompt and found
none. There was none: the run followed a goal and short answers.

1. **2026-12-05 18:57:56 UTC, operator prompt:** “oki give me the plan for whats next”
2. **2026-12-05 19:02:20 UTC, goal set by the operator:** the assistant's answer to prompt 1
   (its plan) became the goal. **The wording is the assistant's; the decision to run it is the
   operator's.** Its Terraform items, verbatim:
   > **Prepare S02-18 — #36: real Terraform execution.** Verify the current modules,
   > tool/provider versions, scoped credentials and protected state location. Review plans
   > for private Swift containers, the network/security groups and a checksummed Glance image.
   >
   > **Apply and verify Terraform.** Create the approved resources, confirm private storage
   > and denied anonymous access, then run Terraform again to prove there are no unexpected
   > changes. Save sanitized evidence and the actual prompts used.
3. **Operator answers to the assistant's questions during the run:**
   - 2026-12-06 00:09:59 UTC: “On at `<VM IP>`” and “At least 100 GiB free”
   - 2026-12-06 02:04:44 UTC: the Windows `Get-Volume` reading (110,555,688,960 bytes free)
     and “NO i want to complete all my task as soon as possible”

The VM's private address is masked. No Terraform prompt is reconstructed here. The
commands in the S02-18 live report are what the assistant ran under this goal.

**Source of each item.** All of them come from the operator's local session records, read on
1 January 2027. The records stay private, so reviewers have not seen them.
- **Also in committed evidence:**
  - prompt 1 appears word for word, with the same time, in the
    [archive](../evidence/sprint-2/S02-18-prompt-log-2026-12-06.md) (committed on 6 December);
  - the `Get-Volume` value (110,555,688,960 bytes) and the apply time (02:39:50 UTC) match
    the [live report](../evidence/sprint-2/S02-18-live-terraform-2026-12-06.md) and its JSON;
  - "At least 100 GiB free" matches the 100 GiB floor of both readiness checks.
- **Operator-reported only:** the goal text, the 00:09:59 answers, the 02:04:44 sentence, and
  the statement that no other prompt of those days mentions Terraform.

Whether this completes the Terraform-prompt part of S04-14 AC1 is for the reviewers to
decide on #75.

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
not prove a clean-host rebuild. The 6 December inputs are in the section above.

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
