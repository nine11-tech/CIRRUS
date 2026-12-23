# Privacy design and unresolved decisions
Only synthetic data may be used initially. No student photos, embeddings, real rosters or production datasets in fixtures.
Before any real biometric processing, obtain institutional authorization, explicit informed consent/valid legal basis,
and resolve jurisdiction, applicable RGPD obligations, controller, access/erasure rights and need for impact assessment.
Course participation alone does not establish permission. Provide a non-biometric attendance alternative.
Teacher access must be scoped to their modules; admin and worker privileges separate. Audit access and final decisions
without recording photos, embeddings or secrets in logs. Review unknown/low-confidence/duplicate results manually.
No unreviewed absence becomes final. Minimize collected data and limit processing to authorized attendance use.
Retention durations and deletion SLAs remain pending institutional approval; until resolved, real-data ingestion is blocked.
Deletion must cover Swift originals/references/embeddings, PostgreSQL metadata and backups under a documented policy.
Plan TLS, private Swift ACLs, verified encryption at rest, scoped secrets, state protection and negative access tests.
These controls are requirements, not implemented guarantees. Synthetic-only foundation contains no biometric pipeline.

S01-03 adds a [privacy register](privacy-register.json), [threat model](threat-model.md)
and synthetic authorization/deletion adapter under services/recognition/experiments.
The adapter rejects real data and does not integrate with Keystone or Swift.

S03-07 adds [owner-local synthetic retention](../operations/privacy-retention.md):
explicit configurable Swift expiry, verified header readback, API-absence
reconciliation, transactional PostgreSQL metadata cleanup and append-only audit.
Students and Attendance each own their ledger and database writes; Auth supplies
the trusted Identity boundary. Test evidence uses synthetic Swift responses and
temporary real PostgreSQL, not live Swift/Keystone. A 404 is API absence, not
physical or backup erasure. Real ingestion, production retention, audit/tombstone
durations and backup erasure remain blocked pending institutional approval and
verified deployment procedures. The original experiment is preserved separately.

S03-14 adds a closed [synthetic telemetry boundary](../../contracts/observability-v1.md).
It accepts fixed operational metadata and hashed opaque resource references, not
photos, embeddings, rosters, credentials, signed URLs or exception bodies. Metric
labels contain no resource/correlation IDs. Correlation and hashed references are
restricted linkage metadata; production collection/retention requires institutional
approval. Telemetry cannot authorize processing or finalize attendance. See the
[runbook](../operations/observability.md) and [actual evidence](../evidence/sprint-3/S03-14.md).
