# Prepared PR — Sprint 1 R4 privacy and model feasibility

Branch: feat/s01-r4-privacy-model-feasibility
Base: dev
Published as PR #82 into dev on 2026-11-20. Both Foundation checks passed at
commit ea6283b. Review feedback and subsequent validation are recorded below.

## Proposed PR description

Implement R4's local Sprint 1 acceptance experiments for S01-03 (#3) and S01-04 (#4).
The privacy adapter rehearses authorization and deletion with synthetic data; the
model experiment measures pinned Hugging Face SFace/YuNet inference on generated
pixels. Both leave production services and the canonical backlog unchanged.

S01-03 adds a privacy register, threat model, deny-by-default fake Keystone context,
scoped upload/deletion checks and failure tests. Real data stays disabled even when
consent is simulated; retention and institutional authorization remain unresolved.

S01-04 adds hash-pinned model/license metadata and optional runtime wheels, verified
downloads, deterministic image generation and an actual CPU/RSS evidence report.
Foundation tests remain offline and do not install models. Local environments and
weights remain ignored. Validation and bootstrap tests exclude local experiment
environments while still checking repository-owned files.

Validation: make validate, make test, git diff --check; actual isolated aarch64
inference run and runtime dependency check. Model/fixture/runner/lock checksums
are recorded in the evidence JSON. No cloud, x86_64 execution or accuracy claim.

Refs #3, #4. Request R2/R3 review of privacy policy, claims scope and future deletion
boundaries; R5 should review the experiment pins for the shared version manifest.
Do not mark issues complete until acceptance review and CI pass.

## Prepared review comment: S01-03

Review the privacy register and threat model against local acceptance evidence.
Seventeen fixtures cover three authorized operations and fourteen denials. Additional
tests reject implicit trust, missing scope and a naive clock. Denied operations
leave all synthetic stores intact; deletion removes all three descriptor categories
and replays safely. There is no Keystone validation, Swift operation, real consent
workflow, backup erasure or attendance finalization in this adapter.

## Prepared review comment: S01-04

The selected SFace FP32 and YuNet files and licenses were downloaded and verified
at full Hugging Face commit SHAs. The actual local CPU report includes timing,
whole-process peak RSS and input hashes. YuNet detects zero faces in this artificial
scene; SFace is measured separately on a prepared crop, without persisting vectors.
Please review this as execution feasibility, not detection/recognition accuracy.
INT8 is a documented alternative and has not been benchmarked; x86_64 remains unrun.

## Local review checklist

- Canonical IDs, acceptance criteria, dependencies and roles unchanged.
- No production service, REST/Kafka schema or provisioning boundary changed.
- No credentials, real photos, embeddings, weights or Terraform state added.
- Optional experiment dependencies are exact and hash-pinned; normal CI is offline.
- Real-data processing blocked; institutional retention decisions remain pending.
- S01-03 reviewed before S01-04; full combined review completed before approval request.
- R1, R2, R3 and R5 supplied feedback on ea6283b. R3 requested a deletion fix,
  and R2/R5 requested evidence corrections. Re-review of the correction is pending.

## Final self-review findings

- Changed fake auth contexts to unverified by default and added a regression test.
- Kept detection and prepared-crop inference distinct in the evidence after observing zero detections.
- Excluded ignored local environments from bootstrap copies and Markdown/shell validation;
  a positive/failure test confirms repository-owned broken links still fail.
- Made dependency failure tests independent of the developer's Python minor version;
  added an explicit rejection test for an unmeasured optional runtime.
- Verified the committed evidence's runner/dependency/model hashes against current files.
- make validate and all 27 tests pass; the isolated environment passes pip check.


## Review corrections on 2026-11-22

Deletion now retains the primary ownership descriptor until both dependent stores
are cleared. Tests inject a storage failure before and after each of the three
removals. Wrong-subject, wrong-module and wrong-project retries preserve remaining
data, while the authorized retry completes cleanup. Residual data without trusted
ownership is rejected for manual reconciliation. This adapter rehearses sequential
in-memory failures. Durable cross-service recovery remains future integration work.

Publication and previous CI results are tied to ea6283b above. Local validation of
these corrections passes all 31 tests. The correction requires remote CI and peer
re-review after publication. A fresh benchmark records exposed CPU identity and raw timings
in S01-04-aarch64-review.json. The initial evidence remains tied to its original
runner at ea6283b.


## Teammate feedback disposition

| Reviewer concern | Disposition and evidence |
| --- | --- |
| R1 partial storage failure coverage | Implemented before/after failure injection at all three removals, unauthorized retries and authorized recovery |
| R1/R2/R3/R5 stale publication and CI claims | Corrected all three cited documents, tying previous successful CI to ea6283b |
| R1 spoofing and malicious image uploads | Added both threats and required controls to the threat model |
| R1 CPU identity and detailed samples | Implemented and executed a fresh aarch64 benchmark with raw samples and exposed CPU fields |
| R3 authorization after primary removal | Primary ownership retained through dependent cleanup, orphaned residuals rejected, regression tests fail on the previous implementation |
| R3 durable PostgreSQL/Swift deletion | Documented integration follow-up for R2/R3, with durable scope, idempotent retries, audit and reconciliation required before real storage |
| R5 integration CPU rerun | Documented Sprint 2 R4/R2 checkpoint requirement, x86_64 execution remains pending |
| R5 glibc image base | Documented manylinux/glibc requirement, R5 owns image/version choice in S01-06 |
| R5 macOS/Windows environment | Added explicit Linux VM/container guidance |
| R5 optional benchmark CI | Recorded R5 follow-up in S01-11 |
| R5 shared manifest reuse | Recorded that S01-06 should reference both existing locks |

The future integration items above are tracked reviewer follow-ups. Their execution
requires the respective owner and integration environment. Current Sprint 1 review
covers the local experiment, its failure cases and measured synthetic evidence.
