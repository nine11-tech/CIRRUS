-- S02-06: load only inside a disposable transaction and ROLLBACK after checks.
-- psql -f resolves this relative include against this fixture file.
\ir base.sql
SELECT students.bind_verified_actor('synthetic-admin', 'synthetic-audit-request');
UPDATE students.enrollments SET state = 'withdrawn'
 WHERE module_id = 'synthetic-module' AND student_id = 'SYN-006';
