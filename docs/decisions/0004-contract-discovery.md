# ADR 0004 — Discoverable roster, recognition and saved review contracts

Status: S01-08 proposal addressing R1 review, without runtime implementation.
Authority: merged [S01-02 rules](../domain/attendance-rules.md), official brief
and unchanged canonical roadmap. The five service boundaries remain unchanged.

Students owns the authorized selection of the current official roster. Its
GET `/modules/{module_id}/rosters/current` returns the immutable snapshot and
version, with server-determined `official` and `current` flags. Attendance verifies
the selection through authenticated REST at session creation. Publication of a
new roster never rewrites an existing session. Discovery adds no new publication
or snapshot-freeze business policy.

Attendance owns stored session photos; recognition owns jobs and protected
results. Upload acknowledges storage and durable scheduling, without promising
synchronous job creation. Listing photos and querying recognition by both
`session_id` and `photo_id` permits recovery after refresh. Empty job discovery is
an explicit eventual-consistency state. Terminal job status exposes a persisted
result, including failed/incomplete outcomes. Kafka envelopes and partition keys
are preserved; the consumer validates the fetched result and its bindings before
any attendance effect. No bytes, embeddings or signed URLs enter events.

Saved partial reviews use a separate draft contract. They cannot count as the
complete human evidence required by S01-02 or by S01-09's immutable `reviews`
constraints. GET `/sessions/{session_id}/review` exposes the latest saved work and
its saved/current revisions; PUT `/review-draft` saves partial reasoned work.
POST `/reviews` still requires every student's P/A decision and all resolutions;
POST `/finalizations` still requires the exact current complete review.
An implementation will need separate draft persistence under attendance ownership
in a later approved persistence task. This change adds no migration or weakened
constraint. S01-09 was inspected read-only at branch
`feat/S01-09-postgresql-schema` at commit `8431890857cb47a07b10a328369cf4588d979083`.

Student and module creation use a verified human admin grant on the
server-configured Keystone project for students administration. Review writes
and finalization require verified human teacher or admin grants for the session
module. Each resolution points to a recorded S01-09 flag for the exact result
and detection. Manual P/A changes remain individual decisions. Finalization
records the verified finalizer and the reason supplied for that action.

Every CSV download requires current authenticated module-scoped
`attendance.export`, derived from the trusted session snapshot. Revocation denies
subsequent downloads; `Cache-Control: no-store` prevents reusable cached CSVs.
Keystone remains the identity and authorization authority. Action names in
`x-authorization` specify contract requirements, not a deployed role matrix.

The [contract handbook](../../contracts/README.md) defines the workflow, errors,
revision transitions, privacy and local frontend reference resolution. Synthetic
adapters prove only offline contract scenarios; real IAM, durable scheduling,
concurrency and deployment remain future integration evidence.
