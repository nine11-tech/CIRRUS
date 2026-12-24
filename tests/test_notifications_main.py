"""The notifications entry point (issue #61): --from-environment builds the deployed service from
its settings and refuses missing or unsafe ones before it connects to anything.

Offline: the PostgreSQL connection and the Kafka loop are injected. The same start against a
real cluster, as the notifications_worker role, is in tests/test_postgresql_notifications.py.
"""
import contextlib
import importlib.util
import io
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import traceback
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'services/notifications'))
from notifications import __main__ as entry, postgres, runner  # noqa: E402

PEM = '-----BEGIN CERTIFICATE-----\nc3ludGhldGlj\n-----END CERTIFICATE-----\n'
DSN = 'host=cirrus-postgres dbname=cirrus user=notifications_worker'  # no password: offline only


class Fake:
    def __init__(self):
        self.calls, self.closed = [], 0

    def connect(self, dsn):
        self.calls.append(('connect', dsn))
        return self

    def run(self, kafka, bootstrap, conn, telemetry=None):
        self.calls.append(('run', bootstrap, conn is self))

    def close(self):
        self.closed += 1


class FromEnvironmentTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        self.ca = self.folder / 'ca.pem'
        self.ca.write_text(PEM, encoding='utf-8')
        self.dsn = self.write_dsn('dsn', DSN + '\n')

    def write_dsn(self, name, text, mode=0o400):
        path = self.folder / name
        path.write_text(text, encoding='utf-8')
        path.chmod(mode)
        return path

    def environ(self, **changes):
        env = {'KAFKA_BOOTSTRAP_SERVERS': 'cirrus-kafka:9092', 'CIRRUS_KAFKA_CA_FILE': str(self.ca),
               'CIRRUS_NOTIFICATIONS_DSN_FILE': str(self.dsn)}
        env.update(changes)
        return {k: v for k, v in env.items() if v is not None}

    def start(self, environ, argv=('--from-environment',)):
        fake = Fake()
        entry.main(list(argv), environ, kafka=object(), connect_postgres=fake.connect, run=fake.run)
        return fake

    def refused(self, environ, fragment, argv=('--from-environment',)):
        fake = Fake()
        with self.assertRaises(SystemExit) as caught, contextlib.redirect_stderr(io.StringIO()):
            entry.main(list(argv), environ, kafka=object(), connect_postgres=fake.connect, run=fake.run)
        self.assertIn(fragment, str(caught.exception))
        self.assertEqual(fake.calls, [])  # Refused before any connection.

    def test_starts_from_its_settings(self):
        fake = self.start(self.environ())
        self.assertEqual(fake.calls, [('connect', DSN), ('run', 'cirrus-kafka:9092', True)])
        self.assertEqual(fake.closed, 1)
        fake = self.start(self.environ(KAFKA_BOOTSTRAP_SERVERS='kafka-0.cirrus:9092,kafka-1.cirrus:9093'))
        self.assertEqual(fake.calls[1][1], 'kafka-0.cirrus:9092,kafka-1.cirrus:9093')

    def test_the_connection_is_closed_when_the_loop_stops(self):
        fake = Fake()

        def run(*args, **kwargs):
            raise runner.CommitFailed('synthetic')
        with self.assertRaises(runner.CommitFailed):
            entry.main(['--from-environment'], self.environ(), kafka=object(), connect_postgres=fake.connect, run=run)
        self.assertEqual(fake.closed, 1)

    def test_missing_settings_are_refused(self):
        for name in ('KAFKA_BOOTSTRAP_SERVERS', 'CIRRUS_KAFKA_CA_FILE', 'CIRRUS_NOTIFICATIONS_DSN_FILE'):
            for value in (None, '', ' padded '):
                with self.subTest(name=name, value=value):
                    self.refused(self.environ(**{name: value}), name)

    def test_bad_kafka_addresses_are_refused(self):
        for value in ('cirrus-kafka', 'cirrus-kafka:0', 'cirrus-kafka:70000', 'a:1,,b:2', 'ssl://cirrus-kafka:9092',
                      'cirrus-kafka:9092 ', '-bad:9092'):
            with self.subTest(value):
                self.refused(self.environ(KAFKA_BOOTSTRAP_SERVERS=value), 'KAFKA_BOOTSTRAP_SERVERS')

    def test_kafka_is_never_plaintext(self):
        no_pem = self.folder / 'not-a-ca'
        no_pem.write_text('synthetic\n', encoding='utf-8')
        for value in ('relative/ca.pem', str(self.folder / 'missing.pem'), str(self.folder), str(no_pem)):
            with self.subTest(value):
                self.refused(self.environ(CIRRUS_KAFKA_CA_FILE=value), 'CIRRUS_KAFKA_CA_FILE')

    def test_unsafe_dsn_files_are_refused(self):
        link = self.folder / 'link'
        link.symlink_to(self.dsn)
        hard = self.folder / 'hard'
        os.link(self.dsn, hard)
        cases = {
            'relative': ('dsn', 'absolute path'),
            'missing': (str(self.folder / 'absent'), 'cannot be opened'),
            'symlink': (str(link), 'cannot be opened'),
            'two links': (str(hard), 'one link'),
            'readable by others': (str(self.write_dsn('wide', DSN, 0o644)), 'mode 0400 or 0600'),
            'a folder': (str(self.folder), 'regular file'),
            'empty': (str(self.write_dsn('empty', '\n')), 'one DSN line'),
            'two lines': (str(self.write_dsn('two', DSN + '\n' + DSN + '\n')), 'one DSN line'),
            'too large': (str(self.write_dsn('large', 'x' * (entry.MAX_DSN_BYTES + 1))), 'too large'),
        }
        for label, (path, fragment) in cases.items():
            with self.subTest(label):
                self.refused(self.environ(CIRRUS_NOTIFICATIONS_DSN_FILE=path), fragment)

    def test_modes_do_not_mix(self):
        self.refused(self.environ(), '', argv=('--from-environment', '--db', '/tmp/n.db'))
        self.refused(self.environ(), '', argv=())
        self.refused(self.environ(), '', argv=('--from-environment', '--bootstrap', 'x:1'))
        self.refused(self.environ(), '', argv=('--bootstrap', 'x:1'))

    def test_the_local_mode_is_unchanged(self):
        fake = Fake()
        calls = []

        def run(kafka, bootstrap, conn, telemetry=None):
            calls.append((bootstrap, conn.execute('PRAGMA journal_mode').fetchone()[0]))
        path = self.folder / 'notifications.db'
        entry.main(['--bootstrap', 'localhost:9092', '--db', str(path)], {}, kafka=object(),
                   connect_postgres=fake.connect, run=run)
        self.assertEqual(calls, [('localhost:9092', 'wal')])
        self.assertEqual(fake.calls, [])


@unittest.skipUnless(importlib.util.find_spec('psycopg'), 'needs psycopg (services/notifications/requirements.lock)')
class MalformedDsnTests(FromEnvironmentTests):
    """A DSN that does not parse stops the start with a fixed message. psycopg's own error quotes
    the offending text (a password with an unquoted space, say), and a traceback reaches the pod
    log, so neither the exit message nor any chained exception may carry a part of the DSN."""
    MARKER = 'synthetic-marker-ZQX7'
    BAD = (f'host=/nonexistent dbname=cirrus user=notifications_worker {MARKER}',
           f'host=/nonexistent dbname=cirrus sslkey=/run/key {MARKER} user=notifications_worker')
    MESSAGE = 'FAIL: the file of CIRRUS_NOTIFICATIONS_DSN_FILE must hold a PostgreSQL DSN'

    # Only the tests below: the inherited ones run in FromEnvironmentTests.
    for _name in [n for n in dir(FromEnvironmentTests) if n.startswith('test_')]:
        locals()[_name] = None
    del _name

    def test_the_adapter_never_quotes_a_malformed_dsn(self):
        for dsn in self.BAD:
            with self.subTest(dsn=dsn.replace(self.MARKER, '<marker>')):
                with self.assertRaises(postgres.MalformedDsn) as caught:
                    postgres.connect(dsn, lock_timeout_seconds=1)
                shown = ''.join(traceback.format_exception(caught.exception))
                self.assertNotIn(self.MARKER, shown)
                self.assertNotIn('nonexistent', shown)

    def test_the_start_stops_with_a_fixed_message(self):
        runs = []
        for number, dsn in enumerate(self.BAD):
            with self.subTest(case=number):
                self.dsn = self.write_dsn(f'bad-{number}', dsn + '\n')
                with self.assertRaises(SystemExit) as caught:
                    entry.main(['--from-environment'], self.environ(), kafka=object(),
                               run=lambda *args, **kwargs: runs.append(args))
                self.assertEqual(str(caught.exception), self.MESSAGE)
                self.assertNotIn(self.MARKER, ''.join(traceback.format_exception(caught.exception)))
        self.assertEqual(runs, [])

    def test_the_process_stderr_never_shows_it(self):
        # The real process, as the pod runs it: python3 -B -m services.notifications.notifications.
        for number, dsn in enumerate(self.BAD):
            with self.subTest(case=number):
                self.dsn = self.write_dsn(f'process-{number}', dsn + '\n')
                env = {k: v for k, v in os.environ.items() if not k.startswith(('PG', 'CIRRUS_', 'KAFKA_'))}
                env.update(self.environ(), PYTHONPATH=str(ROOT))
                result = subprocess.run([sys.executable, '-B', '-m', 'services.notifications.notifications',
                                         '--from-environment'], cwd=ROOT, env=env, text=True,
                                        capture_output=True, timeout=60)
                self.assertEqual((result.returncode, result.stdout, result.stderr.strip()), (1, '', self.MESSAGE))


@unittest.skipUnless(importlib.util.find_spec('psycopg'), 'needs psycopg (services/notifications/requirements.lock)')
class WholeDsnTests(FromEnvironmentTests):
    """libpq fills any field the DSN leaves out from its PG* variables, ~/.pgpass (PGPASSFILE) and
    the service file (PGSERVICE, PGSERVICEFILE). The start refuses all of these, naming the
    variable or key, never its value. PG* names libpq never reads (the postgres image sets PGDATA,
    PG_MAJOR and PG_VERSION) are allowed."""
    MARKER = 'synthetic-marker-ZQX8'
    WHOLE = 'host=/nonexistent-cirrus dbname=cirrus user=notifications_worker password=synthetic-login-key'
    # Copied from the PostgreSQL 18 docs, libpq-envars.html (32.15), all 42 names.
    DOCUMENTED = frozenset({
        'PGHOST', 'PGSSLNEGOTIATION', 'PGHOSTADDR', 'PGPORT', 'PGDATABASE', 'PGUSER', 'PGPASSWORD',
        'PGPASSFILE', 'PGREQUIREAUTH', 'PGCHANNELBINDING', 'PGSERVICE', 'PGSERVICEFILE', 'PGOPTIONS',
        'PGAPPNAME', 'PGSSLMODE', 'PGREQUIRESSL', 'PGSSLCOMPRESSION', 'PGSSLCERT', 'PGSSLKEY',
        'PGSSLCERTMODE', 'PGSSLROOTCERT', 'PGSSLCRL', 'PGSSLCRLDIR', 'PGSSLSNI', 'PGREQUIREPEER',
        'PGSSLMINPROTOCOLVERSION', 'PGSSLMAXPROTOCOLVERSION', 'PGGSSENCMODE', 'PGKRBSRVNAME', 'PGGSSLIB',
        'PGGSSDELEGATION', 'PGCONNECT_TIMEOUT', 'PGCLIENTENCODING', 'PGTARGETSESSIONATTRS',
        'PGLOADBALANCEHOSTS', 'PGMINPROTOCOLVERSION', 'PGMAXPROTOCOLVERSION',
        'PGDATESTYLE', 'PGTZ', 'PGGEQO', 'PGSYSCONFDIR', 'PGLOCALEDIR'})
    # What the official postgres image sets (the hosted CI job runs in it), and a made-up name.
    IGNORED = {'PGDATA': '/var/lib/postgresql/data', 'PG_MAJOR': '18', 'PG_VERSION': '18.1',
               'PGSYNTHETIC': 'synthetic'}

    for _name in [n for n in dir(FromEnvironmentTests) if n.startswith('test_')]:
        locals()[_name] = None
    del _name

    def setUp(self):
        super().setUp()
        # The adapter reads the real process environment, as libpq does: start each test clean.
        patcher = mock.patch.dict(os.environ, {k: v for k, v in os.environ.items() if not k.startswith('PG')},
                                  clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)

    def assertRefused(self, error, *names):
        shown = ''.join(traceback.format_exception(error))
        for name in names:
            self.assertIn(name, str(error))
        self.assertNotIn(self.MARKER, shown)

    def test_the_list_is_the_documented_one_and_covers_this_libpq(self):
        from psycopg import pq
        self.assertEqual(len(self.DOCUMENTED), 42)
        self.assertEqual(postgres.LIBPQ_VARIABLES - self.DOCUMENTED, {'PGOAUTHCAFILE'})
        self.assertLessEqual(self.DOCUMENTED, postgres.LIBPQ_VARIABLES)
        # A newer libpq that reads another variable for a connection option fails here.
        reported = {option.envvar.decode() for option in pq.Conninfo.get_defaults() if option.envvar}
        self.assertLessEqual(reported, postgres.LIBPQ_VARIABLES, f'libpq {pq.version()}')

    def test_each_libpq_variable_stops_the_start_before_kafka(self):
        for name in sorted(postgres.LIBPQ_VARIABLES):
            with self.subTest(variable=name):
                fake = Fake()
                with self.assertRaises(SystemExit) as caught:
                    entry.main(['--from-environment'], self.environ(**{name: self.MARKER}, **self.IGNORED),
                               kafka=object(), connect_postgres=fake.connect, run=fake.run)
                self.assertRefused(caught.exception, name, 'FAIL: PostgreSQL environment variables are set')
                # Exactly this variable is named: the ignored ones set alongside it are not.
                self.assertIn(f'are set ({name}):', str(caught.exception))
                self.assertEqual(fake.calls, [])

    def test_each_libpq_variable_is_refused_by_the_adapter(self):
        for name in sorted(postgres.LIBPQ_VARIABLES):
            with self.subTest(variable=name), mock.patch.dict(os.environ, {name: self.MARKER}):
                with self.assertRaises(postgres.IncompleteDsn) as caught:
                    postgres.connect(self.WHOLE, lock_timeout_seconds=1)
                self.assertRefused(caught.exception, name)

    def test_variables_libpq_never_reads_do_not_block_the_start(self):
        # The hosted CI failure at fd95b1e: the postgres image's PGDATA, PG_MAJOR and PG_VERSION.
        fake = Fake()
        entry.main(['--from-environment'], self.environ(**self.IGNORED), kafka=object(),
                   connect_postgres=fake.connect, run=fake.run)
        self.assertEqual([call[0] for call in fake.calls], ['connect', 'run'])
        import psycopg
        with mock.patch.dict(os.environ, self.IGNORED):
            # Past every check: the connection itself fails, as /nonexistent-cirrus has no server.
            with self.assertRaises(psycopg.OperationalError):
                postgres.connect(self.WHOLE, lock_timeout_seconds=1)

    def test_each_missing_field_is_refused(self):
        from psycopg.conninfo import conninfo_to_dict, make_conninfo
        for key in postgres.REQUIRED_KEYS:
            with self.subTest(missing=key):
                params = conninfo_to_dict(self.WHOLE)
                del params[key]
                with self.assertRaises(postgres.IncompleteDsn) as caught:
                    postgres.connect(make_conninfo(**params), lock_timeout_seconds=1)
                self.assertRefused(caught.exception, f'must name {key} itself')
                params[key] = ''  # Empty is missing too.
                with self.assertRaises(postgres.IncompleteDsn):
                    postgres.connect(make_conninfo(**params), lock_timeout_seconds=1)

    def test_a_service_or_password_file_key_is_refused(self):
        for extra in (f'service={self.MARKER}', f'passfile=/run/{self.MARKER}'):
            key = extra.split('=')[0]
            with self.subTest(key=key):
                with self.assertRaises(postgres.IncompleteDsn) as caught:
                    postgres.connect(f'{self.WHOLE} {extra}', lock_timeout_seconds=1)
                self.assertRefused(caught.exception, f'must not name {key}')

    def run_process(self, dsn, **variables):
        self.dsn = self.write_dsn(f'process-{len(variables)}', dsn + '\n')
        env = {k: v for k, v in os.environ.items() if not k.startswith(('PG', 'CIRRUS_', 'KAFKA_'))}
        env.update(self.environ(), PYTHONPATH=str(ROOT), **variables)
        return subprocess.run([sys.executable, '-B', '-m', 'services.notifications.notifications',
                               '--from-environment'], cwd=ROOT, env=env, text=True, capture_output=True,
                              timeout=60)

    def test_a_dsn_completed_from_the_environment_is_refused(self):
        # #199's proof: a DSN file holding only connect_timeout, the rest from the environment.
        pgpass = self.folder / 'pgpass'
        pgpass.write_text(f'*:*:*:*:{self.MARKER}\n', encoding='utf-8')
        pgpass.chmod(0o600)
        result = self.run_process('connect_timeout=5', PGHOST='/nonexistent-cirrus', PGUSER='notifications_worker',
                                  PGDATABASE='cirrus', PGPASSFILE=str(pgpass))
        self.assertEqual((result.returncode, result.stdout), (1, ''))
        self.assertIn('FAIL: PostgreSQL environment variables are set (PGDATABASE, PGHOST, PGPASSFILE, PGUSER)',
                      result.stderr)
        self.assertNotIn(self.MARKER, result.stderr)
        # Without the variables, the same file is refused for what it leaves out.
        result = self.run_process('connect_timeout=5')
        self.assertEqual(result.returncode, 1)
        self.assertIn('the DSN must name host, dbname, user, password itself', result.stderr)

    def test_libpq_never_opens_a_password_file_once_the_password_is_given(self):
        # libpq warns on stderr whenever it opens a .pgpass that others can read. Without a password
        # (the control) it opens ~/.pgpass; with the whole DSN, as the adapter requires, it does not.
        home = self.folder / 'home'
        home.mkdir()
        (home / '.pgpass').write_text(f'*:*:*:*:{self.MARKER}\n', encoding='utf-8')
        (home / '.pgpass').chmod(0o644)
        script = ('import sys, psycopg\nfrom notifications import postgres\n'
                  'try:\n    (postgres.connect if sys.argv[2] == "adapter" else psycopg.connect)(sys.argv[1], '
                  '**({"lock_timeout_seconds": 1} if sys.argv[2] == "adapter" else {}))\n'
                  'except psycopg.OperationalError:\n    pass\n')
        env = {k: v for k, v in os.environ.items() if not k.startswith('PG')}
        env.update(HOME=str(home), PYTHONPATH=str(ROOT / 'services/notifications'))

        def stderr(dsn, how):
            return subprocess.run([sys.executable, '-B', '-c', script, dsn, how], env=env, text=True,
                                  capture_output=True, timeout=60).stderr
        control = stderr('host=/nonexistent-cirrus dbname=cirrus user=notifications_worker', 'psycopg')
        self.assertIn('WARNING: password file', control)
        self.assertNotIn('password file', stderr(self.WHOLE, 'adapter'))


class TransientTests(unittest.TestCase):
    def test_postgresql_lock_and_serialization_failures_are_retried(self):
        class Error(Exception):
            def __init__(self, sqlstate):
                self.sqlstate = sqlstate
        for state in ('55P03', '40001', '40P01'):
            self.assertTrue(runner.transient(Error(state)), state)
        for state in ('42501', '23505', None):  # permission denied, unique violation, no state
            self.assertFalse(runner.transient(Error(state)), state)
        self.assertFalse(postgres.transient(ValueError('x')))


if __name__ == '__main__':
    unittest.main()
