-- S02-05. Apply once after 001_initial.sql, with the Students migration role.
BEGIN;
CREATE TABLE students.mutation_receipts (
    subject_id students.identifier NOT NULL,
    operation varchar(20) NOT NULL CHECK (
        operation IN ('createStudent', 'createModule', 'setEnrollment', 'createRosterSnapshot')
    ),
    resource varchar(129) NOT NULL,
    idempotency_key students.identifier NOT NULL,
    request_digest varchar(64) NOT NULL CHECK (request_digest ~ '^[0-9a-f]{64}$'),
    result_value students.identifier NOT NULL,
    CHECK (operation <> 'setEnrollment' OR result_value IN ('enrolled', 'withdrawn')),
    PRIMARY KEY (subject_id, operation, resource, idempotency_key)
);
COMMIT;
