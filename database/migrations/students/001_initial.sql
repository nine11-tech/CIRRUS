-- S01-09, students ownership only. Run once on a fresh database with psql -X.
BEGIN;
CREATE SCHEMA students;
REVOKE ALL ON SCHEMA students FROM PUBLIC;

CREATE DOMAIN students.identifier AS varchar(64)
    CHECK (VALUE COLLATE "C" ~ '^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$');
CREATE DOMAIN students.label AS varchar(200)
    CHECK (VALUE ~ '[^[:space:]]');

CREATE TABLE students.students (
    student_id students.identifier PRIMARY KEY,
    student_name students.label NOT NULL,
    created_at timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE students.modules (
    module_id students.identifier PRIMARY KEY,
    module_name students.label NOT NULL,
    created_at timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE students.enrollments (
    module_id students.identifier NOT NULL REFERENCES students.modules,
    student_id students.identifier NOT NULL REFERENCES students.students,
    state varchar(9) NOT NULL CHECK (state IN ('enrolled', 'withdrawn')),
    updated_at timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (module_id, student_id)
);
CREATE INDEX enrollments_student_idx ON students.enrollments (student_id);

-- Metadata only: no image, vector, signed URL or credentials.
CREATE TABLE students.reference_objects (
    reference_id students.identifier PRIMARY KEY,
    student_id students.identifier NOT NULL REFERENCES students.students,
    container students.identifier NOT NULL,
    object_id students.identifier NOT NULL,
    etag varchar(32) NOT NULL CHECK (etag ~ '^[a-f0-9]{32}$'),
    recorded_at timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE (container, object_id)
);
CREATE INDEX reference_objects_student_idx ON students.reference_objects (student_id);

CREATE TABLE students.roster_snapshots (
    snapshot_id students.identifier PRIMARY KEY,
    module_id students.identifier NOT NULL REFERENCES students.modules,
    roster_version integer NOT NULL CHECK (roster_version > 0),
    source_id students.identifier NOT NULL,
    captured_at timestamptz NOT NULL,
    captured_by students.identifier NOT NULL,
    correlation_id students.identifier NOT NULL,
    row_count integer NOT NULL CHECK (row_count BETWEEN 1 AND 1000),
    UNIQUE (module_id, roster_version)
);
CREATE TABLE students.roster_rows (
    snapshot_id students.identifier NOT NULL REFERENCES students.roster_snapshots,
    student_id students.identifier NOT NULL REFERENCES students.students,
    roster_position integer NOT NULL CHECK (roster_position > 0),
    student_name students.label NOT NULL,
    PRIMARY KEY (snapshot_id, student_id),
    UNIQUE (snapshot_id, roster_position)
);
CREATE INDEX roster_rows_student_idx ON students.roster_rows (student_id);

CREATE FUNCTION students.reject_change() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'Official snapshots are immutable' USING ERRCODE = '23514';
END;
$$;
CREATE TRIGGER immutable_snapshot BEFORE UPDATE OR DELETE ON students.roster_snapshots
    FOR EACH ROW EXECUTE FUNCTION students.reject_change();
CREATE TRIGGER immutable_roster_row BEFORE UPDATE OR DELETE ON students.roster_rows
    FOR EACH ROW EXECUTE FUNCTION students.reject_change();

CREATE FUNCTION students.check_roster_position() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE size integer;
BEGIN
    SELECT row_count INTO size FROM students.roster_snapshots
        WHERE snapshot_id = NEW.snapshot_id FOR UPDATE;
    IF NEW.roster_position > size THEN
        RAISE EXCEPTION 'Roster position exceeds declared size' USING ERRCODE = '23514';
    END IF;
    RETURN NEW;
END;
$$;
CREATE TRIGGER roster_position_bound BEFORE INSERT ON students.roster_rows
    FOR EACH ROW EXECUTE FUNCTION students.check_roster_position();

-- Header and all rows must be inserted in ONE transaction. Positive distinct
-- positions <= row_count and exactly row_count rows imply contiguous 1..N.
CREATE FUNCTION students.check_complete_roster() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF (SELECT count(*) FROM students.roster_rows WHERE snapshot_id = NEW.snapshot_id)
        <> NEW.row_count THEN
        RAISE EXCEPTION 'Incomplete official roster' USING ERRCODE = '23514';
    END IF;
    RETURN NULL;
END;
$$;
CREATE CONSTRAINT TRIGGER complete_roster AFTER INSERT ON students.roster_snapshots
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW
    EXECUTE FUNCTION students.check_complete_roster();
COMMIT;
