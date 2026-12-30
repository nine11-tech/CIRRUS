-- Synthetic Attendance-owned fixture, committed only in the isolated rehearsal cluster.
BEGIN;
INSERT INTO attendance.roster_snapshots
 (snapshot_id,module_id,roster_version,source_id,captured_at,copied_by,correlation_id,row_count)
 VALUES ('s03-23-roster','synthetic-module',1,'synthetic-admin-list',
         '2026-01-01T09:00:00Z','synthetic-worker','synthetic-correlation',6);
INSERT INTO attendance.roster_rows (snapshot_id,student_id,roster_position,student_name) VALUES
 ('s03-23-roster','SYN-003',1,'Synthetic Student Gamma'),
 ('s03-23-roster','SYN-001',2,'Synthetic Student Alpha'),
 ('s03-23-roster','SYN-006',3,'Synthetic Student Zeta'),
 ('s03-23-roster','SYN-002',4,'Synthetic Student Beta'),
 ('s03-23-roster','SYN-005',5,'Synthetic Student Epsilon'),
 ('s03-23-roster','SYN-004',6,'Synthetic Student Delta');
INSERT INTO attendance.sessions (session_id,snapshot_id,created_by,correlation_id)
 VALUES ('s03-23-session','s03-23-roster','synthetic-teacher','synthetic-correlation');
COMMIT;
