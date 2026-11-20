# Prepared PR — Sprint 1 R4 privacy and model feasibility

Branch: feat/s01-r4-privacy-model-feasibility
Base: dev
Publication: pending user approval; no push or PR creation performed.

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
- Peer review and remote branch CI remain pending publication.

## Final self-review findings

- Changed fake auth contexts to unverified by default and added a regression test.
- Kept detection and prepared-crop inference distinct in the evidence after observing zero detections.
- Excluded ignored local environments from bootstrap copies and Markdown/shell validation;
  a positive/failure test confirms repository-owned broken links still fail.
- Made dependency failure tests independent of the developer's Python minor version;
  added an explicit rejection test for an unmeasured optional runtime.
- Verified the committed evidence's runner/dependency/model hashes against current files.
- make validate and all 27 tests pass; the isolated environment passes pip check.
