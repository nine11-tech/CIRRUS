"""S02-06 PostgreSQL migration runner. Requires an explicit database name.

Never supplies a connection target implicitly; tests use TemporaryPostgres.
No concurrent runner invocation on the same database is supported.
"""
import argparse
import hashlib
from pathlib import Path
import re
import shutil
import subprocess
import sys

ROOT = Path(__file__).resolve().parent
MIGRATIONS = (
    'students/001_initial.sql',
    'attendance/001_initial.sql',
    'students/002_sensitive_audit.sql',
    'students/003_enrollment_identity_truncate.sql',
    'students/004_mutation_receipts.sql',
    'attendance/002_photo_upload_outbox.sql',
    'recognition/001_results.sql',
    'attendance/003_service_runtime.sql',
    'students/005_synthetic_retention.sql',
    'attendance/004_synthetic_retention.sql',
    'notifications/001_inbox.sql',
    'students/006_module_created_at_guard.sql',
    'attendance/005_recognition_event_receipts.sql',
)
AUDIT = MIGRATIONS[2]
AUDIT_HARDENING = MIGRATIONS[3]
HISTORY = """CREATE SCHEMA IF NOT EXISTS cirrus_migrations;
CREATE TABLE IF NOT EXISTS cirrus_migrations.history (
    event_id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    migration text NOT NULL,
    checksum char(64) NOT NULL,
    operation text NOT NULL CHECK (operation IN ('apply', 'rollback')),
    recorded_at timestamptz NOT NULL DEFAULT clock_timestamp()
);"""


def run(database, sql, psql='psql'):
    result = subprocess.run([psql, '-X', '-qAt', '-v', 'ON_ERROR_STOP=1',
                             '--dbname', database], input=sql, text=True,
                            capture_output=True, timeout=60)
    if result.returncode:
        raise RuntimeError(result.stderr.strip() or result.stdout.strip())
    return result.stdout.strip()


def literal(value):
    return "'" + value.replace("'", "''") + "'"


def file_sql(name):
    data = (ROOT / 'migrations' / name).read_bytes()
    sql = data.decode('utf-8')
    # S01-09 migrations own BEGIN/COMMIT. The runner owns the outer transaction.
    if name.endswith('001_initial.sql'):
        sql = re.sub(r'^BEGIN;\s*', '', sql, count=1, flags=re.M)
        sql = re.sub(r'COMMIT;\s*$', '', sql)
    return sql, hashlib.sha256(data).hexdigest()


def history(database, psql):
    # A malformed/foreign history table is an error, never an empty history.
    if run(database, "SELECT to_regclass('cirrus_migrations.history') IS NOT NULL;", psql) == 'f':
        existing = run(database, "SELECT count(*) FROM pg_namespace WHERE nspname IN ('students','attendance');", psql)
        if existing != '0':
            raise RuntimeError('Existing service schema has no migration history; manual reconciliation required')
        return []
    rows = run(database, 'SELECT migration, checksum, operation FROM cirrus_migrations.history ORDER BY event_id;', psql)
    return [line.split('|') for line in rows.splitlines()] if rows else []


def apply(database, psql='psql', migrations=MIGRATIONS):
    rows = history(database, psql)
    states = {}
    for name, checksum, operation in rows:
        if name not in MIGRATIONS:
            raise RuntimeError(f'Unknown migration in history: {name}')
        expected = file_sql(name)[1]
        if checksum != expected:
            raise RuntimeError(f'Checksum drift: {name}')
        if operation == 'apply' and states.get(name) == 'apply':
            raise RuntimeError(f'Duplicate migration history: {name}')
        states[name] = operation
    for name in migrations:
        if name not in MIGRATIONS:
            raise RuntimeError(f'Unapproved migration: {name}')
        sql, checksum = file_sql(name)
        if states.get(name) == 'apply':
            continue
        previous = MIGRATIONS[:MIGRATIONS.index(name)]
        if any(states.get(item) != 'apply' for item in previous):
            raise RuntimeError(f'Migration order violation before {name}')
        script = (HISTORY + '\n' + sql + '\nINSERT INTO cirrus_migrations.history'
                  '(migration, checksum, operation) VALUES '
                  f'({literal(name)}, {literal(checksum)}, \'apply\');')
        # -1 wraps every statement, including the history entry, in one transaction.
        result = subprocess.run([psql, '-X', '-qAt', '-1', '-v', 'ON_ERROR_STOP=1',
                                 '--dbname', database], input=script, text=True,
                                capture_output=True, timeout=60)
        if result.returncode:
            raise RuntimeError(f'{name}: {result.stderr.strip()}')
        states[name] = 'apply'


def rollback_audit(database, psql='psql'):
    rows = history(database, psql)
    if not rows or rows[-1][2] != 'apply' or rows[-1][0] not in (AUDIT, AUDIT_HARDENING):
        raise RuntimeError('Only the latest applied audit migrations can be rolled back')
    current = rows[-1][0]
    if rows[-1][1] != file_sql(current)[1]:
        raise RuntimeError('Checksum drift: ' + current)
    if current == AUDIT_HARDENING and not any(
        name == AUDIT and operation == 'apply' for name, _, operation in rows
    ):
        raise RuntimeError('Audit hardening has no applied 002 predecessor')
    if current == AUDIT_HARDENING:
        audit_rows = [(checksum, operation) for name, checksum, operation in rows if name == AUDIT]
        if not audit_rows or audit_rows[-1] != (file_sql(AUDIT)[1], 'apply'):
            raise RuntimeError('Checksum drift or missing applied 002 audit migration')
    script = ("DO $$ BEGIN IF EXISTS (SELECT 1 FROM students.sensitive_audit) THEN "
              "RAISE EXCEPTION 'Historical audit rows make rollback irreversible'; "
              "END IF; END $$;\n")
    for name in ((AUDIT_HARDENING, AUDIT) if current == AUDIT_HARDENING else (AUDIT,)):
        checksum = file_sql(name)[1]
        script += (ROOT / 'rollback' / name).read_text() + '\n'
        script += ('INSERT INTO cirrus_migrations.history(migration, checksum, operation) VALUES '
                   f"({literal(name)}, {literal(checksum)}, 'rollback');\n")
    result = subprocess.run([psql, '-X', '-qAt', '-1', '-v', 'ON_ERROR_STOP=1',
                             '--dbname', database], input=script, text=True,
                            capture_output=True, timeout=60)
    if result.returncode:
        raise RuntimeError(result.stderr.strip())


def baseline_s01_09(database, reference, psql='psql'):
    """Explicitly adopt an identical S01-09 schema, retaining all business rows."""
    if database == reference:
        raise RuntimeError('Baseline reference must be a separate database')
    if run(database, "SELECT to_regclass('cirrus_migrations.history') IS NULL;", psql) != 't':
        raise RuntimeError('Target already has migration history')
    if run(reference, "SELECT to_regclass('cirrus_migrations.history') IS NULL;", psql) != 't':
        raise RuntimeError('Reference must be a clean S01-09 bootstrap')
    dump = shutil.which('pg_dump')
    if not dump:
        raise RuntimeError('pg_dump is required for baseline verification')

    def schema(db):
        result = subprocess.run([dump, '--schema-only', '--no-owner', '--no-comments',
                                 '--schema=students', '--schema=attendance', '--dbname', db],
                                text=True, capture_output=True, timeout=60)
        if result.returncode:
            raise RuntimeError(f'Cannot inspect {db}: {result.stderr.strip()}')
        return '\n'.join(line for line in result.stdout.splitlines()
                         if not line.startswith(('\\restrict ', '\\unrestrict ')))

    if schema(database) != schema(reference):
        raise RuntimeError('S01-09 schema differs from verified reference; no baseline written')
    initial = MIGRATIONS[:2]
    inserts = '\n'.join(
        'INSERT INTO cirrus_migrations.history(migration, checksum, operation) VALUES '
        f"({literal(name)}, {literal(file_sql(name)[1])}, 'apply');" for name in initial)
    result = subprocess.run([psql, '-X', '-qAt', '-1', '-v', 'ON_ERROR_STOP=1',
                             '--dbname', database], input=HISTORY + '\n' + inserts,
                            text=True, capture_output=True, timeout=60)
    if result.returncode:
        raise RuntimeError(f'Baseline failed: {result.stderr.strip()}')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('operation', choices=('apply', 'rollback-audit', 'baseline-s01-09'))
    parser.add_argument('--database', required=True)
    parser.add_argument('--reference-database')
    args = parser.parse_args()
    try:
        if args.operation == 'apply':
            apply(args.database)
        elif args.operation == 'rollback-audit':
            rollback_audit(args.database)
        elif args.reference_database:
            baseline_s01_09(args.database, args.reference_database)
        else:
            raise RuntimeError('baseline-s01-09 requires --reference-database')
    except (RuntimeError, subprocess.TimeoutExpired) as error:
        print(f'Migration failed: {error}', file=sys.stderr)
        sys.exit(1)
