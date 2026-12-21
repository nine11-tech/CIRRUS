-- S01-14 deterministic smoke fixture. Synthetic rows only; this is not R3's P/A rule set.
SELECT 'profile=data';
SELECT 'server_version_num=' || current_setting('server_version_num');
SELECT 'encoding=' || current_setting('server_encoding') || ' timezone=' || current_setting('TimeZone');
CREATE TEMP TABLE smoke_roster (
    student_ref text PRIMARY KEY,
    status char(1) NOT NULL CHECK (status IN ('P', 'A'))
);
INSERT INTO smoke_roster VALUES ('SYN-003', 'P'), ('SYN-001', 'P'), ('SYN-002', 'A');
SELECT 'roster=' || string_agg(student_ref || ':' || status, ',' ORDER BY student_ref) FROM smoke_roster;
SELECT 'present=' || count(*) FILTER (WHERE status = 'P') || ' absent=' || count(*) FILTER (WHERE status = 'A')
FROM smoke_roster;
SELECT 'status=ok';
