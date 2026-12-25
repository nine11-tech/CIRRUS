# Recognition V1 read model

Status: proposed implementation for the S03-24 application interface gap (#61).

Recognition owns a PostgreSQL read model of immutable terminal jobs and results.
The worker persists the validated result before announcing recognition.completed
and committing the source offset. A failed write stops processing and leaves the
source uncommitted. The table stores a digest of the complete photo.stored payload,
excluding the transport envelope correlation. A changed payload for the same photo
goes to the minimized DLQ and its source offset advances; a database outage leaves
the offset open. Redelivery of the same payload after a process restart republishes
the stored terminal result with its original correlation and stable result ID, since
the prior database write may have succeeded before Kafka confirmation. Downstream
consumers must deduplicate by result ID. It does not write Attendance or
Students tables, and stores no photo bytes or embeddings. Identity proposals are
sensitive service data and require deployment retention/access policy.

The read API obtains the current session and stored photo from Attendance REST,
never Attendance SQL. Both routes are verified HTTPS with the configured CA,
no redirects or ambient proxies, bounded reads and timeouts. A separately scoped
Attendance read bearer is reread from an owner-only file (since
[ADR 0008](0008-access-rights.md): obtained and renewed with an application credential;
the file is for tests only). Missing, expired or
revoked service credentials fail closed; there is no cached grant or local user
fallback. The host must supply and rotate that credential, with permission to
read the relevant session/photo binding. This is not a competing identity store.

A caller must have current recognition.read on the trusted resource module.
The Recognition-only Keystone factory derives that action from the same freshly
verified teacher group/project assignment used by the checkpoint validator;
a token role label alone grants nothing. Worker/service readers require a
separately reviewed trusted validator factory and actual module grants; the
teacher factory does not invent service grants. Host-side policy and the broader
Auth/Students/Attendance teacher actions remain separate integration work.

Job discovery returns items=[] only after verifying and authorizing a stored
photo with no visible persisted job. No teacher-created jobs or synthetic success
fallback exists. The first read-model version exposes terminal jobs; queued or
running jobs are not yet persisted. A bounded client polling timeout remains
necessary if the event is rejected into the DLQ before result persistence.

Default inference can emit actual detections as unknown candidates, with no
invented identity matches; detections require human resolution. Zero faces are
incomplete. A completed job with unknown faces means processing completed, not
that the students were identified or attendance finalized. Enrolled identity
matching remains a separate recognition backend boundary. No classroom accuracy,
real cluster deployment or burst acceptance is asserted by the local tests.
