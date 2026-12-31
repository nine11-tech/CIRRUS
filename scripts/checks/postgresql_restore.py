"""S04-05: backup and restore synthetic data in an exclusively owned cluster."""
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import time

from scripts.checks.postgresql import ROOT, TemporaryPostgres

FIXTURES = ROOT / 'tests/fixtures/postgresql'


class VerificationError(AssertionError):
    """Safe, value-free diagnostic produced by the synthetic verification."""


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
 INSERT INTO notifications.requests (notification_id,finalization_id,recipient_id,channel,session_id,
 module_id,correlation_id,finalized_at,status,created_at) VALUES
 ('synthetic-notification','synthetic-final','synthetic-teacher','in_app','synthetic-session',
 'synthetic-module','synthetic-correlation','2026-01-01T10:01:00Z','queued','2026-01-01T10:01:00Z');
 INSERT INTO notifications.receipts VALUES ('synthetic-consumer','synthetic-event',repeat('b',64),
 'synthetic-notification','2026-01-01T10:01:00Z');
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
        CASE WHEN p.contype IN ('f','p','u','x') THEN pg_get_constraintdef(p.oid) ELSE '' END
        FROM pg_constraint p JOIN pg_class c ON c.oid=p.conrelid
        JOIN pg_namespace n ON n.oid=c.relnamespace
        WHERE n.nspname IN ('students','attendance','recognition','notifications','cirrus_migrations')
        ORDER BY 1;""")
    if cluster.sql("""SELECT count(*) FROM pg_constraint p JOIN pg_class c ON c.oid=p.conrelid
        JOIN pg_namespace n ON n.oid=c.relnamespace WHERE n.nspname IN
        ('students','attendance','recognition','notifications','cirrus_migrations')
        AND p.contype IN ('f','c') AND NOT p.convalidated;""").strip() != '0':
        raise VerificationError('Unvalidated foreign key or check constraint')
    catalog = cluster.sql("""SELECT item FROM (
        SELECT 'trigger:'||n.nspname||'.'||c.relname||':'||t.tgname||':'||t.tgenabled::text||':'||pg_get_triggerdef(t.oid) item
          FROM pg_trigger t JOIN pg_class c ON c.oid=t.tgrelid JOIN pg_namespace n ON n.oid=c.relnamespace
          WHERE NOT t.tgisinternal AND n.nspname IN ('students','attendance','recognition','notifications','cirrus_migrations')
        UNION ALL SELECT 'index:'||schemaname||'.'||tablename||':'||indexname||':'||indexdef
          FROM pg_indexes WHERE schemaname IN ('students','attendance','recognition','notifications','cirrus_migrations')
        UNION ALL SELECT 'function:'||n.nspname||'.'||p.proname||':'||pg_get_function_identity_arguments(p.oid)||':'||pg_get_functiondef(p.oid)
          FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace WHERE p.prokind='f'
          AND n.nspname IN ('students','attendance','recognition','notifications','cirrus_migrations')
        UNION ALL SELECT 'view:'||schemaname||'.'||viewname||':'||definition FROM pg_views
          WHERE schemaname IN ('students','attendance','recognition','notifications','cirrus_migrations')
        ) objects ORDER BY item;""")
    return rows, constraints, catalog


def verify(before, after):
    if before != after:
        changed = sorted(k for k in set(before[0]) | set(after[0]) if before[0].get(k) != after[0].get(k))
        raise VerificationError(f'Row mismatch tables={changed}; constraints={before[1] != after[1]}; '
                             f'triggers/indexes/functions/views={before[2] != after[2]}')
    rows = after[0]
    for name, count in {'students.students': 6, 'students.roster_rows': 6,
                        'attendance.roster_rows': 6, 'attendance.sessions': 1,
                        'attendance.review_decisions': 6, 'attendance.finalizations': 1,
                        'attendance.result_receipts': 1, 'attendance.mutation_receipts': 1,
                        'attendance.audit_log': 1, 'attendance.finalization_outbox': 1,
                        'notifications.requests': 1, 'notifications.receipts': 1}.items():
        if len(rows.get(name, [])) != count:
            raise VerificationError(f'Required synthetic evidence is missing: {name}')
    from database.migrate import MIGRATIONS, file_sql
    history = sorted(rows['cirrus_migrations.history'], key=lambda item: item['event_id'])
    if [(x['migration'], x['checksum'], x['operation']) for x in history] != [
            (name, file_sql(name)[1], 'apply') for name in MIGRATIONS]:
        raise VerificationError('Migration history mismatch')


def export_child(database):
    """Run only in a child whose libpq environment was constructed by the rehearsal."""
    allowed = {'PGHOST', 'PGPORT', 'PGUSER', 'PGPASSFILE', 'PGCONNECT_TIMEOUT', 'PGTZ', 'PGSERVICEFILE'}
    if ({key for key in os.environ if key.startswith('PG')} != allowed
            or os.environ.get('PGSERVICEFILE') != os.devnull
            or not Path(os.environ.get('PGHOST', '')).is_absolute()
            or os.environ.get('PGUSER') != 'cirrus_test'):
        raise RuntimeError('Unsafe export environment')
    from psycopg.conninfo import make_conninfo
    from services.attendance import runtime_store
    from services.auth.policy import Identity
    operation = json.loads((ROOT / 'contracts/http/v1/attendance.openapi.json').read_text(encoding='utf-8'))[
        'paths']['/sessions/{session_id}/export']['get']
    identity = Identity('synthetic-teacher', 'synthetic-project', frozenset({'teacher'}), True,
                        module_permissions={'synthetic-module': frozenset({'attendance.export'})})
    if database not in ('cirrus_schema_test', 'cirrus_restore_test'):
        raise RuntimeError('Unexpected export database')
    dsn = make_conninfo(host=os.environ['PGHOST'], port=os.environ['PGPORT'],
                        user=os.environ['PGUSER'], dbname=database)
    db = runtime_store.postgres_connector(dsn)()
    try:
        target = db.execute("SELECT current_database() AS db, current_user AS role, "
                            "inet_server_addr() IS NULL AS local, current_setting('port') AS port, "
                            "current_setting('unix_socket_directories') AS socket").fetchone()
        if (target['db'] != database or target['role'] != os.environ['PGUSER'] or not target['local']
                or target['port'] != os.environ['PGPORT'] or target['socket'] != os.environ['PGHOST']):
            raise RuntimeError('Unexpected export connection target')
        status, csv = runtime_store.execute(db, operation, {'session_id': 'synthetic-session'}, None,
                                            identity, 'synthetic-project', None, 'synthetic-export', None)
        if status != 200:
            raise VerificationError('Synthetic authorized export failed')
        return csv
    finally:
        db.rollback()
        db.close()


def export(cluster, database):
    env = {key: value for key, value in cluster.env.items() if not key.startswith('PG')}
    for key in ('PGHOST', 'PGPORT', 'PGUSER', 'PGPASSFILE', 'PGCONNECT_TIMEOUT', 'PGTZ'):
        env[key] = cluster.env[key]
    env['PGSERVICEFILE'] = os.devnull
    try:
        result = subprocess.run([sys.executable, '-B', '-m', 'scripts.checks.postgresql_restore',
                                 '--export-child', database], cwd=ROOT, env=env, check=True,
                                capture_output=True, text=True, timeout=60)
        return json.loads(result.stdout)
    except (OSError, ValueError, subprocess.SubprocessError):
        raise RuntimeError('Isolated authorized export failed; output suppressed') from None


def check_integrity(cluster):
    try:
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
      BEGIN
        UPDATE attendance.audit_log SET reason='synthetic-tamper';
        RAISE EXCEPTION 'immutable audit accepted';
      EXCEPTION WHEN check_violation THEN NULL; END;
    END $$;""")
    except (OSError, subprocess.SubprocessError):
        raise VerificationError('Restored integrity probe failed') from None


def check_backup_location(backup):
    # Source archives and locked-down CI checkouts may not expose .git.
    repositories = [ROOT, *(parent for parent in ROOT.parents if (parent / '.git').exists())]
    if any(backup.resolve().is_relative_to(repo) for repo in repositories):
        raise RuntimeError('Temporary backup must be outside the repository')


def system_tempdir():
    # Resolve Python's platform default with operator temp overrides removed,
    # without modifying the caller's process environment or tempfile cache.
    env = {k: v for k, v in os.environ.items() if k not in ('TMPDIR', 'TEMP', 'TMP') and not k.startswith('PG')}
    try:
        result = subprocess.run([sys.executable, '-I', '-c', 'import tempfile; print(tempfile.gettempdir())'],
                                env=env, text=True, capture_output=True, check=True, timeout=30)
        directory = Path(result.stdout.strip()).resolve(strict=True)
    except (OSError, subprocess.SubprocessError):
        raise RuntimeError('Unable to locate a safe temporary directory') from None
    check_backup_location(directory / 'cirrus-rehearsal-probe')
    return str(directory)


def rehearse(*, require_pinned=True):
    # CI may set TMPDIR inside its checkout. Use the system temporary directory
    # explicitly so the helper's data and archive never enter that checkout.
    with TemporaryPostgres(tempdir=system_tempdir()) as cluster:
        # TemporaryPostgres creates a private Unix-socket-only cluster, applies the
        # complete migration chain and removes only its own private directory.
        version = cluster.sql('SHOW server_version;').strip()
        if require_pinned and version.split()[0] != '18.7':
            raise RuntimeError('PostgreSQL 18.7 is required for this rehearsal')
        cluster.sql('BEGIN;\n' + (FIXTURES / 'base.sql').read_text(encoding='utf-8') +
                    (FIXTURES / 'review.sql').read_text(encoding='utf-8') + FINAL + '\nCOMMIT;')
        if cluster.sql('SELECT current_database();').strip() != 'cirrus_schema_test':
            raise RuntimeError('Unexpected source database')
        csv_before = export(cluster, 'cirrus_schema_test')
        before = snapshot(cluster)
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
        if cluster.sql('SELECT current_database();').strip() != 'cirrus_restore_test':
            raise RuntimeError('Unexpected restored database')
        after = snapshot(cluster)
        verify(before, after)
        check_integrity(cluster)
        csv_after = export(cluster, 'cirrus_restore_test')
        if csv_before != csv_after or csv_after.encode() != (ROOT / 'tests/fixtures/attendance/expected-reviewed.csv').read_bytes():
            raise VerificationError('Authorized synthetic CSV export mismatch')
        return {'status': 'PASS', 'postgres_version': version,
                'backup_bytes': size, 'backup_seconds': round(backup_seconds, 3),
                'restore_seconds': round(restore_seconds, 3),
                'table_counts': {key: len(value) for key, value in after[0].items()},
                'constraints': 'names, validation and non-CHECK definitions matched',
                'catalog': 'ordinary triggers, indexes, functions and views matched',
                'authorized_csv': 'matched golden fixture'}


def main():
    try:
        if len(sys.argv) == 3 and sys.argv[1] == '--export-child':
            print(json.dumps(export_child(sys.argv[2])))
        elif len(sys.argv) == 1:
            def terminate(signum, _frame):
                raise SystemExit(128 + signum)
            signal.signal(signal.SIGTERM, terminate)
            print(json.dumps(rehearse(), indent=2))
        else:
            raise RuntimeError('Invalid arguments')
    except Exception as error:
        # Never print subprocess diagnostics or environment values.
        if isinstance(error, VerificationError):
            print(f'Restore rehearsal failed: {error}', file=sys.stderr)
        else:
            print(f'Restore rehearsal failed: {type(error).__name__}', file=sys.stderr)
        raise SystemExit(1)


if __name__ == '__main__':
    main()
