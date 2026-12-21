# ADR 0003 — Isolated recognition feasibility experiment

Status: proposed experiment result for R4/peer review; no production model approval.
Scope: S01-03 and S01-04. No service boundary or provisioning change.

Keep privacy scenarios and model feasibility under services/recognition/experiments.
The policy adapter is an in-memory test double supplied with fake verified Keystone
claims; it is never an identity store or substitute authentication service. It rejects
real-data use while institutional authorization, retention and erasure policy remain
unresolved. Production REST, Kafka and database contracts remain with their owners.

For CPU feasibility, measure the Hugging Face OpenCV SFace FP32 recognizer with a
prepared synthetic crop and the YuNet detector with a separate artificial scene.
SFace INT8 is a smaller candidate with pinned metadata, not an executed comparison.
No real face, student photo or embedding is committed. The experiment keeps feature
vectors in transient memory and reports only shape/finite checks and aggregate timings.

The [model lock](../../services/recognition/experiments/models.lock.json) pins full
repository commits, model SHA-256, size and license checksum. The
[dependency lock](../../services/recognition/experiments/requirements.lock) isolates
OpenCV and NumPy with immutable Linux wheel hashes. Downloads are verified and stay
under ignored .local/. Foundation CI remains dependency-free and runs offline
positive/failure tests; actual inference is a separate explicit command.

This experiment avoids premature framework or deployment choices. It supplies R5
with model/runtime pins for S01-06 and R2 with a measured local process peak for
resource discussion. It does not establish the final host budget, target CPU image
compatibility, accuracy, threshold or institutional permission. S02-09/S03-08 must
evaluate authorized face data and threshold behavior before any operational choice.
