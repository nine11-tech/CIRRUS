"""S04-05: backup and restore synthetic data in an exclusively owned cluster."""
import json
import os
from pathlib import Path
import subprocess
import time

from scripts.checks.postgresql import ROOT, TemporaryPostgres

FIXTURES = ROOT / 'tests/fixtures/postgresql'
FINAL = """INSERT INTO attendance.finalizations
 (finalization_id,session_id,result_id,review_id,finalized_by,finalized_at,reason,correlation_id)
 VALUES ('synthetic-final','synthetic-session','synthetic-result-1','synthetic-review',
 'synthetic-finalizer','2026-01-01T10:01:00Z','Synthetic human approval','synthetic-correlation');
 INSERT INTO attendance.result_receipts VALUES ('synthetic-result-1', repeat('a',64));
 INSERT INTO attendance.mutation_receipts VALUES ('synthetic-teacher','finalize','synthetic-session',
 'synthetic-key',repeat('b',64),'synthetic-final',4,'finalized',201);
 INSERT INTO attendance.audit_log (session_id,actor_id,correlation_id,action,finalization_id,reason)
 VALUES ('synthetic-session','synthetic-teacher','synthetic-correlation','finalize','synthetic-final','Synthetic approval');
 INSERT INTO attendance.finalization_outbox (event_id,session_id) VALUES ('synthetic-event-final','synthetic-session');
"""


def command(args, env):
    try:
        subprocess.run(args, env=env, check=True, stdout=subprocess.DEVNULL,
                       stderr=subprocess.DEVNULL, timeout=120)
    except (OSError, subprocess.SubprocessError):
        raise RuntimeError('PostgreSQL backup or restore command failed; output suppressed') from None


def snapshot(cluster):
    """Compare all service rows and constraint definitions without printing row data."""
    tables = cluster.sql("""SELECT quote_ident(schemaname)||'.'||quote_ident(tablename)
        FROM pg_tables WHERE schemaname IN ('students','attendance','recognition',
        'notifications','cirrus_migrations') ORDER BY 1;""").splitlines()
    rows = {}
    for table in tables:
        rows[table] = json.loads(cluster.sql(
            f"SELECT COALESCE(json_agg(j ORDER BY j::text),'[]'::json) FROM "
            f"(SELECT to_jsonb(t) AS j FROM {table} t) x;"))
    constraints = cluster.sql("""SELECT n.nspname||'.'||c.relname||':'||p.conname||':'||
        p.contype::text||':'||p.convalidated::text||':'||
        CASE WHEN p.contype='f' THEN pg_get_constraintdef(p.oid) ELSE '' END
        FROM pg_constraint p JOIN pg_class c ON c.oid=p.conrelid
        JOIN pg_namespace n ON n.oid=c.relnamespace
        WHERE n.nspname IN ('students','attendance','recognition','notifications','cirrus_migrations')
        ORDER BY 1;""")
    if cluster.sql("""SELECT count(*) FROM pg_constraint p JOIN pg_class c ON c.oid=p.conrelid
        JOIN pg_namespace n ON n.oid=c.relnamespace WHERE n.nspname IN
        ('students','attendance','recognition','notifications','cirrus_migrations')
        AND p.contype IN ('f','c') AND NOT p.convalidated;""").strip() != '0':
        raise AssertionError('Unvalidated foreign key or check constraint')
    return rows, constraints


def verify(before, after):
    if before != after:
        changed = sorted(k for k in set(before[0]) | set(after[0]) if before[0].get(k) != after[0].get(k))
        raise AssertionError(f'Restored data differs in {changed}; constraints differ: {before[1] != after[1]}')
    rows = after[0]
    for name, count in {'students.students': 6, 'students.roster_rows': 6,
                        'attendance.roster_rows': 6, 'attendance.sessions': 1,
                        'attendance.review_decisions': 6, 'attendance.finalizations': 1,
                        'attendance.result_receipts': 1, 'attendance.mutation_receipts': 1,
                        'attendance.audit_log': 1, 'attendance.finalization_outbox': 1}.items():
        if len(rows.get(name, [])) != count:
            raise AssertionError('Required synthetic evidence is missing')
    from database.migrate import MIGRATIONS, file_sql
    history = sorted(rows['cirrus_migrations.history'], key=lambda item: item['event_id'])
    if [(x['migration'], x['checksum'], x['operation']) for x in history] != [
            (name, file_sql(name)[1], 'apply') for name in MIGRATIONS]:
        raise AssertionError('Migration history mismatch')


def export(cluster):
    """Exercise contract authorization and the actual CSV serializer, without persisting read audit."""
    from psycopg.conninfo import make_conninfo
    from services.attendance import runtime_store
    from services.auth.policy import Identity
    operation = json.loads((ROOT / 'contracts/http/v1/attendance.openapi.json').read_text(encoding='utf-8'))[
        'paths']['/sessions/{session_id}/export']['get']
    identity = Identity('synthetic-teacher', 'synthetic-project', frozenset({'teacher'}), True,
                        module_permissions={'synthetic-module': frozenset({'attendance.export'})})
    dsn = make_conninfo(host=cluster.env['PGHOST'], port=cluster.env['PGPORT'],
                        user=cluster.env['PGUSER'], dbname=cluster.env['PGDATABASE'])
    db = runtime_store.postgres_connector(dsn)()
    try:
        status, csv = runtime_store.execute(db, operation, {'session_id': 'synthetic-session'}, None,
                                            identity, 'synthetic-project', None, 'synthetic-export', None)
        if status != 200:
            raise AssertionError('Synthetic authorized export failed')
        return csv
    finally:
        db.rollback()
        db.close()


def check_integrity(cluster):
    cluster.sql("""DO $$ BEGIN
      BEGIN
        INSERT INTO students.students (student_id,student_name) VALUES ('bad id','Synthetic');
        RAISE EXCEPTION 'invalid identifier accepted';
      EXCEPTION WHEN check_violation THEN NULL; END;
      BEGIN
        INSERT INTO students.enrollments (module_id,student_id,state)
          VALUES ('missing-module','SYN-001','enrolled');
        RAISE EXCEPTION 'invalid foreign key accepted';
      EXCEPTION WHEN foreign_key_violation THEN NULL; END;
    END $$;""")


def check_backup_location(backup):
    # Source archives and locked-down CI checkouts may not expose .git.
    repositories = [ROOT, *(parent for parent in ROOT.parents if (parent / '.git').exists())]
    if any(backup.resolve().is_relative_to(repo) for repo in repositories):
        raise RuntimeError('Temporary backup must be outside the repository')


def rehearse(*, require_pinned=True):
    # CI may set TMPDIR inside its checkout. Use the system temporary directory
    # explicitly so the helper's data and archive never enter that checkout.
    with TemporaryPostgres(tempdir='/tmp') as cluster:
        # TemporaryPostgres creates a private Unix-socket-only cluster, applies the
        # complete migration chain and removes only its own private directory.
        version = cluster.sql('SHOW server_version;').strip()
        if require_pinned and version.split()[0] != '18.7':
            raise RuntimeError('PostgreSQL 18.7 is required for this rehearsal')
        cluster.sql('BEGIN;\n' + (FIXTURES / 'base.sql').read_text(encoding='utf-8') +
                    (FIXTURES / 'review.sql').read_text(encoding='utf-8') + FINAL + '\nCOMMIT;')
        before = snapshot(cluster)
        csv_before = export(cluster)
        backup = cluster.path / 'synthetic.dump'
        # Refuse an in-repository temporary location, including linked worktrees.
        check_backup_location(backup)
        fd = os.open(backup, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        os.close(fd)
        bindir = Path(cluster.bins['psql']).parent
        start = time.monotonic()
        command([str(bindir / 'pg_dump'), '--format=custom', '--no-owner', '--no-acl',
                 '--file', str(backup), '--dbname', 'cirrus_schema_test'], cluster.env)
        backup_seconds = time.monotonic() - start
        size = backup.stat().st_size
        cluster.sql('CREATE DATABASE cirrus_restore_test;')
        start = time.monotonic()
        command([str(bindir / 'pg_restore'), '--exit-on-error', '--no-owner', '--no-acl',
                 '--dbname', 'cirrus_restore_test', str(backup)], cluster.env)
        restore_seconds = time.monotonic() - start
        cluster.env['PGDATABASE'] = 'cirrus_restore_test'
        after = snapshot(cluster)
        verify(before, after)
        check_integrity(cluster)
        csv_after = export(cluster)
        if csv_before != csv_after or csv_after.encode() != (ROOT / 'tests/fixtures/attendance/expected-reviewed.csv').read_bytes():
            raise AssertionError('Authorized synthetic CSV export mismatch')
        return {'status': 'PASS', 'postgres_version': version,
                'backup_bytes': size, 'backup_seconds': round(backup_seconds, 3),
                'restore_seconds': round(restore_seconds, 3),
                'table_counts': {key: len(value) for key, value in after[0].items()},
                'constraints': 'matched and validated', 'authorized_csv': 'matched golden fixture'}


if __name__ == '__main__':
    try:
        print(json.dumps(rehearse(), indent=2))
    except Exception as error:
        # Never print subprocess diagnostics or environment values.
        print(f'Restore rehearsal failed: {type(error).__name__}', file=__import__('sys').stderr)
        raise SystemExit(1)
