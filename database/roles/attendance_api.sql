-- services/attendance (store.py, outbox.py, http.py /healthz): the S02-19 upload path.
-- Same least privilege as tests/integration/checkpoint1_postgres.py. FOR UPDATE on sessions
-- needs an UPDATE grant, so only the columns the upload changes are granted.
GRANT USAGE ON SCHEMA attendance TO attendance_api;
GRANT SELECT ON attendance.sessions, attendance.roster_snapshots, attendance.finalizations
    TO attendance_api;
GRANT UPDATE (revision, current_result_id) ON attendance.sessions TO attendance_api;
GRANT SELECT, INSERT ON attendance.photo_upload_requests, attendance.outbox TO attendance_api;
-- Only the columns the upload and the outbox change: never the digest, ETag, object or binding.
GRANT UPDATE (state, stored_at) ON attendance.photo_upload_requests TO attendance_api;
GRANT UPDATE (published_at) ON attendance.outbox TO attendance_api;
GRANT INSERT ON attendance.photo_objects TO attendance_api;
