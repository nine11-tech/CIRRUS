-- Only safe when no historical audit rows exist; the runner checks this first.
DROP TRIGGER audit_reference_edit ON students.reference_objects;
DROP TRIGGER audit_enrollment_edit ON students.enrollments;
DROP TRIGGER audit_module_edit ON students.modules;
DROP TRIGGER audit_student_edit ON students.students;
DROP FUNCTION students.record_sensitive_edit();
DROP TRIGGER immutable_audit ON students.sensitive_audit;
DROP FUNCTION students.reject_audit_change();
DROP TABLE students.sensitive_audit;
DROP FUNCTION students.bind_verified_actor(students.identifier, students.identifier);
DROP TABLE students.audit_context;
