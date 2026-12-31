# S01-03 privacy and authorization rehearsal

Owner: R4 Anass. Support: R2 Khalid and R3 Hamza. GitHub issue: #3.
This is an executable design experiment using synthetic descriptors. It is not a
Keystone integration, upload endpoint, deletion worker or compliance certification.

The [privacy register](privacy-register.json) records purpose, location, owner and
retention for photos, derived biometrics, metadata, consent, results, audit, backups
and credentials. Production retention periods and erasure SLAs require institutional
approval. Real ingestion remains disabled, including when a test says consent was
recorded. No real student photo is accepted or used in the experiment.

The future institutional controller must approve the purpose, legal basis, explicit
consent process, retention periods, access/erasure process, jurisdiction and impact
assessment. Students need a non-biometric attendance route without penalty. Consent
withdrawal must prevent new processing and trigger a reviewed deletion workflow.
Human review is mandatory before absence finalization; this adapter never creates
attendance decisions. Policy roles below are test claims, not new identity records.

| Trust boundary / threat | Required control | Local evidence and remaining work |
| --- | --- | --- |
| Browser supplies forged claims | Keystone validation before auth context creation | Unverified context rejected; real token validation belongs to R3 |
| Teacher targets another project or module | Project and module checks on every operation | Upload and deletion deny wrong scope; real endpoints remain future work |
| Worker or student uploads/deletes photos | Least-privilege roles | Worker/student denial fixtures; future workers get separate restricted object access |
| Admin crosses tenant boundary | Admin privilege remains project-scoped | Cross-project privacy admin denied |
| Object ID substituted for another subject | Compare object project, module and subject before deletion | Wrong-subject and wrong-module deletion leaves all stores intact |
| Real photo arrives without consent | Recorded consent plus approved institutional policy | Missing-consent denial; real input stays disabled even with consent |
| Repeated erasure leaves derived material | Retain trusted scope until dependent cleanup completes | Failure injection before/after each removal verifies authorized recovery and rejects unauthorized retries; orphaned data fails closed for reconciliation |
| Logs/events leak biometric data | No images, embeddings or tokens in Kafka/logs; sanitize audit | Adapter audit contains fixed action/outcome only; production correlation/schema checks belong to S01-08 |
| Private object becomes public, stale or exposed | Swift ACL, TLS, encryption, expiry and short-lived access | Design requirement only; real probes and deployment evidence belong to later issues |
| Backups/retries recreate erased data | Deletion tombstones, retry fencing, key/backup expiry and restore filtering | Not implemented here; R2/R3 must define and test restore/erasure before real processing |
| Model bias or low confidence causes absence | Quality checks, unknown state, manual review and alternative route | No accuracy or attendance claims from a synthetic feasibility run |

Run `python3 -m unittest discover -s tests -p test_privacy_experiment.py -v`.
The fixture suite covers authorized upload/deletion and 14 denial scenarios. Its
24-hour descriptor TTL is a test setting, not an institutional retention decision;
it records an expiry but does not run an automatic deletion scheduler.

Deletion rehearsal removes only in-memory object/reference/derived descriptors.
Future erasure must coordinate Swift, recognition, student metadata and attendance
services through contracts, include legal retention exceptions, and verify backups
and in-flight jobs. No real erasure guarantees are established by these tests.


Face spoofing through printed photos, screens or replayed imagery requires an
approved capture policy, spoofing evaluation and human review before finalization.
Malicious image uploads require size/pixel limits, content validation, decoder
isolation and malformed-image failure tests before real ingestion. These controls
remain requirements for the future upload and recognition implementation.

Partial-failure coverage here is sequential and in-memory. Recovery across process
restarts, concurrent workers and real PostgreSQL/Swift operations requires durable
scope metadata and reconciliation in the integration implementation.

S03-07 now provides durable synthetic retention intents, owner-local PostgreSQL
transactions, concurrent-worker serialization and safe replay after unconfirmed
commits. Dedicated worker identity, project, permission, private container and
object-version checks guard the maintenance path. Registered keys cannot be
retargeted/reused through metadata. An API-absence observation is committed with
metadata cleanup; headers, clocks or transport errors alone cannot prove erasure.
See [ADR 0006](../decisions/0006-synthetic-retention.md) and the
[tests/evidence](../evidence/sprint-3/S03-07.md). Live Swift/Keystone, replica/disk
reaping, backup/restore erasure, recognition-derived data, in-flight jobs and
privileged out-of-band object rewrites remain outside the verified evidence.
