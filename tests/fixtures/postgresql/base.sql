-- SYNTHETIC ONLY. Included inside a test transaction; never production seed data.
INSERT INTO students.students (student_id, student_name) VALUES
 ('SYN-003', 'Synthetic Student Gamma'), ('SYN-001', 'Synthetic Student Alpha'),
 ('SYN-006', 'Synthetic Student Zeta'), ('SYN-002', 'Synthetic Student Beta'),
 ('SYN-005', 'Synthetic Student Epsilon'), ('SYN-004', 'Synthetic Student Delta');
INSERT INTO students.modules (module_id, module_name) VALUES ('synthetic-module', 'Synthetic Module');
INSERT INTO students.enrollments (module_id, student_id, state)
 SELECT 'synthetic-module', student_id, 'enrolled' FROM students.students;
INSERT INTO students.reference_objects (reference_id, student_id, container, object_id, etag)
 VALUES ('synthetic-reference', 'SYN-001', 'synthetic-private', 'synthetic-ref-object', '00000000000000000000000000000000');
INSERT INTO students.roster_snapshots
 (snapshot_id, module_id, roster_version, source_id, captured_at, captured_by, correlation_id, row_count)
 VALUES ('synthetic-roster', 'synthetic-module', 1, 'synthetic-admin-list',
 '2026-01-01T09:00:00Z', 'synthetic-admin', 'synthetic-correlation', 6);
INSERT INTO students.roster_rows (snapshot_id, student_id, roster_position, student_name) VALUES
 ('synthetic-roster', 'SYN-003', 1, 'Synthetic Student Gamma'),
 ('synthetic-roster', 'SYN-001', 2, 'Synthetic Student Alpha'),
 ('synthetic-roster', 'SYN-006', 3, 'Synthetic Student Zeta'),
 ('synthetic-roster', 'SYN-002', 4, 'Synthetic Student Beta'),
 ('synthetic-roster', 'SYN-005', 5, 'Synthetic Student Epsilon'),
 ('synthetic-roster', 'SYN-004', 6, 'Synthetic Student Delta');

-- Independent synthetic representation of the authenticated REST response.
-- No cross-service SQL copy is a production integration mechanism.
INSERT INTO attendance.roster_snapshots
 (snapshot_id, module_id, roster_version, source_id, captured_at, copied_by, correlation_id, row_count)
 VALUES ('synthetic-roster', 'synthetic-module', 1, 'synthetic-admin-list',
 '2026-01-01T09:00:00Z', 'synthetic-worker', 'synthetic-correlation', 6);
INSERT INTO attendance.roster_rows (snapshot_id, student_id, roster_position, student_name) VALUES
 ('synthetic-roster', 'SYN-003', 1, 'Synthetic Student Gamma'),
 ('synthetic-roster', 'SYN-001', 2, 'Synthetic Student Alpha'),
 ('synthetic-roster', 'SYN-006', 3, 'Synthetic Student Zeta'),
 ('synthetic-roster', 'SYN-002', 4, 'Synthetic Student Beta'),
 ('synthetic-roster', 'SYN-005', 5, 'Synthetic Student Epsilon'),
 ('synthetic-roster', 'SYN-004', 6, 'Synthetic Student Delta');
INSERT INTO attendance.sessions (session_id, snapshot_id, created_by, created_at, correlation_id)
 VALUES ('synthetic-session', 'synthetic-roster', 'synthetic-teacher', '2026-01-01T09:30:00Z', 'synthetic-correlation');
INSERT INTO attendance.photo_objects (photo_id, session_id, container, object_id, etag, stored_at, stored_by, correlation_id)
 VALUES ('synthetic-photo', 'synthetic-session', 'synthetic-private', 'synthetic-class-object',
 '00000000000000000000000000000000', '2026-01-01T09:40:00Z', 'synthetic-teacher', 'synthetic-correlation');
INSERT INTO attendance.recognition_results
 (result_id, session_id, job_id, event_id, schema_version, outcome, detection_count, received_at, correlation_id)
 VALUES ('synthetic-result-1', 'synthetic-session', 'synthetic-job', 'synthetic-event', '1.0.0', 'completed', 4,
 '2026-01-01T09:50:00Z', 'synthetic-correlation');
UPDATE attendance.sessions SET current_result_id = 'synthetic-result-1', revision = 2
 WHERE session_id = 'synthetic-session';
INSERT INTO attendance.proposals (session_id, result_id, snapshot_id, student_id, proposed_status)
 SELECT 'synthetic-session', 'synthetic-result-1', 'synthetic-roster', student_id,
 CASE WHEN student_id = 'SYN-001' THEN 'P' ELSE NULL END
 FROM attendance.roster_rows;
INSERT INTO attendance.review_flags (session_id, result_id, detection_id) VALUES
 ('synthetic-session', 'synthetic-result-1', 'face-known'),
 ('synthetic-session', 'synthetic-result-1', 'face-duplicate'),
 ('synthetic-session', 'synthetic-result-1', 'face-unknown'),
 ('synthetic-session', 'synthetic-result-1', 'face-ambiguous');
