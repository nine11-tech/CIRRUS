"""The notifications entry point (issue #61): --from-environment builds the deployed service from
its settings and refuses missing or unsafe ones before it connects to anything.

Offline: the PostgreSQL connection and the Kafka loop are injected. The same start against a
real cluster, as the notifications_worker role, is in tests/test_postgresql_notifications.py.
"""
import contextlib
import io
import os
from pathlib import Path
import sys
import tempfile
import unittest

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
