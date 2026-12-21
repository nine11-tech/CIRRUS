-- SYNTHETIC ONLY; six decisions match the S01-02 golden example.
UPDATE attendance.sessions SET revision = 3 WHERE session_id = 'synthetic-session';
INSERT INTO attendance.reviews
 (review_id, session_id, result_id, snapshot_id, session_revision, reviewer_id, reviewed_at, reason, correlation_id)
 VALUES ('synthetic-review', 'synthetic-session', 'synthetic-result-1', 'synthetic-roster', 3,
 'synthetic-reviewer', '2026-01-01T10:00:00Z', 'Explicit synthetic human review', 'synthetic-correlation');
INSERT INTO attendance.review_decisions (review_id, snapshot_id, student_id, status, reason) VALUES
 ('synthetic-review', 'synthetic-roster', 'SYN-003', 'P', 'Present verified by synthetic roll call'),
 ('synthetic-review', 'synthetic-roster', 'SYN-001', 'P', 'Recognized student confirmed and duplicate resolved'),
 ('synthetic-review', 'synthetic-roster', 'SYN-006', 'A', 'Absence explicitly confirmed by synthetic roll call'),
 ('synthetic-review', 'synthetic-roster', 'SYN-002', 'P', 'Unknown identity manually verified'),
 ('synthetic-review', 'synthetic-roster', 'SYN-005', 'P', 'Ambiguity manually resolved'),
 ('synthetic-review', 'synthetic-roster', 'SYN-004', 'A', 'Absence independently verified');
INSERT INTO attendance.review_resolutions
 (review_id, session_id, result_id, snapshot_id, detection_id, student_id, reason) VALUES
 ('synthetic-review', 'synthetic-session', 'synthetic-result-1', 'synthetic-roster', 'face-known', 'SYN-001', 'First detection verified'),
 ('synthetic-review', 'synthetic-session', 'synthetic-result-1', 'synthetic-roster', 'face-duplicate', 'SYN-001', 'Same student; only one attendance row'),
 ('synthetic-review', 'synthetic-session', 'synthetic-result-1', 'synthetic-roster', 'face-unknown', 'SYN-002', 'Unknown manually identified'),
 ('synthetic-review', 'synthetic-session', 'synthetic-result-1', 'synthetic-roster', 'face-ambiguous', 'SYN-005', 'Epsilon identity verified');
