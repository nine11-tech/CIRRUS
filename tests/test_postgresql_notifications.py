"""Notifications on PostgreSQL, as the notifications_worker role (issue #61).

database/roles/notifications_worker.sql must be enough for everything the service does, and the
PostgreSQL adapter must keep the SQLite adapter's guarantees. Rather than restate them, this
module reruns the offline dispatch, delivery and runner tests (tests/test_notifications.py)
against a migrated cluster, with every connection the service code gets opened through
store.connect_postgres as that role (libpq `options=-c role=...`, so the role and its checks are
the real ones). A missing grant shows up as a permission error.

Test-only reads: the tests count rows and read the quarantine table, which the service only
writes (it is granted INSERT alone). Those reads use the bootstrap connection.

It also starts the entry point with --from-environment against the cluster, and checks the
connections it refuses.
"""
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'database'))
sys.path.insert(0, str(ROOT / 'services/notifications'))
import roles  # noqa: E402

ROLE = 'notifications_worker'
# The cluster's socket trusts every login, so this key only satisfies the service's rule that the
# DSN names its own password (postgres.require_whole_dsn).
LOGIN_KEY = 'unused-login-key-0123'
ENABLED = os.environ.get('CIRRUS_POSTGRES_TESTS') == '1'
PEM = '-----BEGIN CERTIFICATE-----\nc3ludGhldGlj\n-----END CERTIFICATE-----\n'


def role_sql(database):
    grants = roles.catalogue()[ROLE]
    # The tests log in as the role over the cluster's private socket (trust): the service refuses
    # any other session_user, so SET ROLE from the bootstrap user is not enough.
    return roles.role_sql(database, ROLE, grants, roles.scram_verifier(LOGIN_KEY))


if ENABLED:
    from psycopg.conninfo import make_conninfo

    from notifications import __main__ as entry, postgres, store  # noqa: E402
    from tests import test_notifications as offline
    from tests.test_postgresql_schema import postgresql

    class Cluster:
        """One migrated cluster per test class, with the role built from the catalogue."""
        tables = ', '.join(f'notifications.{t}' for t in postgres.TABLES)

        def __init__(self, test_class):
            self.cluster = test_class.enterClassContext(postgresql.TemporaryPostgres())
            env = self.cluster.env
            self.cluster.sql(role_sql(env['PGDATABASE']))
            self.admin_dsn = make_conninfo(host=env['PGHOST'], port=env['PGPORT'], dbname=env['PGDATABASE'],
                                           user=env['PGUSER'], password=LOGIN_KEY)
            self.role_dsn = make_conninfo(self.admin_dsn, user=ROLE)
            import psycopg
            raw = psycopg.connect(self.admin_dsn, autocommit=True, row_factory=postgres.row_factory)
            raw.execute('SET search_path TO notifications')
            self.admin = postgres.Connection(raw)
            test_class.addClassCleanup(self.admin.close)

        def empty(self):
            self.admin.execute(f'TRUNCATE {self.tables}')

    class AsRole(postgres.Connection):
        """The service's connection. A test's own statements that the service never runs (a DELETE
        to reset state, a read of the write-only quarantine) go to the bootstrap user."""

        def __init__(self, cluster):
            super().__init__(store.connect_postgres(cluster.role_dsn).raw)
            self.admin = cluster.admin

        def execute(self, sql, params=()):
            verb = sql.lstrip().split(None, 1)[0].upper()
            if verb == 'DELETE' or (verb == 'SELECT' and 'quarantine' in sql):
                return self.admin.execute(sql, params)
            return super().execute(sql, params)

    class PostgresStore:
        """Mixed in before an offline test class: the same tests, on PostgreSQL as the role."""

        @classmethod
        def setUpClass(cls):
            super().setUpClass()
            cls.cluster = Cluster(cls)

        def setUp(self):
            self.cluster.empty()
            paths = set()
            opened = []

            # A test that reopens its database by path gets a new role connection to the same
            # data; a new path is a new, empty database, as a new SQLite file would be.
            def connect(path):
                if path not in paths:
                    paths.add(path)
                    self.cluster.empty()
                conn = AsRole(self.cluster)
                opened.append(conn)
                return conn
            patcher = mock.patch.object(store, 'connect', connect)
            patcher.start()
            self.addCleanup(patcher.stop)
            self.addCleanup(lambda: [c.close() for c in opened if not c.raw.closed])
            super().setUp()

        def counts(self):
            return store.counts(self.cluster.admin)

    class PostgresDispatchTests(PostgresStore, offline.DispatchTests):
        def test_the_connection_is_the_role(self):
            row = self.conn.execute('SELECT current_user AS who').fetchone()
            self.assertEqual(row['who'], ROLE)

    class PostgresDeliveryTests(PostgresStore, offline.DeliveryTests):
        pass

    class PostgresRunnerTests(PostgresStore, offline.RunnerTests):
        pass

    class AdapterTests(unittest.TestCase):
        @classmethod
        def setUpClass(cls):
            cls.cluster = Cluster(cls)

        def test_a_lock_not_granted_in_time_is_transient(self):
            from notifications import runner
            conn = AsRole(self.cluster)
            self.addCleanup(conn.close)
            conn.raw.execute("SET lock_timeout = '100ms'")
            holder = AsRole(self.cluster)
            self.addCleanup(holder.close)
            with holder.transaction():
                with self.assertRaises(Exception) as caught, store.transaction(conn):
                    pass
            self.assertTrue(runner.transient(caught.exception), caught.exception)
            with store.transaction(conn):  # The connection is usable again after the rollback.
                conn.execute('SELECT 1')

        def test_sql_with_a_percent_sign_is_refused(self):
            with self.assertRaises(ValueError):
                postgres.Connection.translate("SELECT '%'")

    class EntryPointTests(unittest.TestCase):
        """python -m ... --from-environment against the cluster, with a fake Kafka and runner."""

        @classmethod
        def setUpClass(cls):
            cls.cluster = Cluster(cls)

        def environ(self, dsn):
            tmp = tempfile.TemporaryDirectory()
            self.addCleanup(tmp.cleanup)
            folder = Path(tmp.name)
            ca, dsn_file = folder / 'ca.pem', folder / 'dsn'
            ca.write_text(PEM, encoding='utf-8')
            dsn_file.write_text(dsn + '\n', encoding='utf-8')
            dsn_file.chmod(0o400)
            return {'KAFKA_BOOTSTRAP_SERVERS': 'cirrus-kafka:9092', 'CIRRUS_KAFKA_CA_FILE': str(ca),
                    'CIRRUS_NOTIFICATIONS_DSN_FILE': str(dsn_file)}

        def start(self, dsn):
            seen = {}

            def run(kafka, bootstrap, conn, telemetry=None):
                seen.update(bootstrap=bootstrap,
                            who=conn.execute('SELECT current_user AS who').fetchone()['who'],
                            path=conn.execute('SHOW search_path').fetchone()['search_path'])
            entry.main(['--from-environment'], self.environ(dsn), kafka=offline.FakeKafka({}), run=run)
            return seen

        def refused(self, dsn, pattern):
            # Refused while connecting, before runner.run creates a consumer: nothing is consumed.
            kafka = offline.FakeKafka({'synthetic.topic': ['synthetic-message']})
            runs = []
            with self.assertRaisesRegex(postgres.UnsafeDatabase, pattern):
                entry.main(['--from-environment'], self.environ(dsn), kafka=kafka,
                           run=lambda *args, **kwargs: runs.append(args))
            self.assertEqual(runs, [])
            self.assertEqual(kafka.queues, {'synthetic.topic': ['synthetic-message']})
            self.assertEqual((kafka.produced, kafka.commits), ([], []))

        def test_starts_as_the_role_with_its_schema_only(self):
            self.assertEqual(self.start(self.cluster.role_dsn),
                             {'bootstrap': 'cirrus-kafka:9092', 'who': ROLE, 'path': 'notifications'})

        def test_refuses_a_superuser(self):
            self.refused(self.cluster.admin_dsn, 'not a superuser')

        def test_refuses_an_unrelated_restricted_role(self):
            # Restricted and able to read the tables, but not the service login.
            sql = self.cluster.cluster.sql
            sql('CREATE ROLE unrelated_reader LOGIN; GRANT USAGE ON SCHEMA notifications TO unrelated_reader; '
                'GRANT SELECT ON ALL TABLES IN SCHEMA notifications TO unrelated_reader;')
            self.addCleanup(sql, 'DROP OWNED BY unrelated_reader; DROP ROLE unrelated_reader;')
            self.refused(make_conninfo(self.cluster.admin_dsn, user='unrelated_reader'),
                         "must be notifications_worker .*not 'unrelated_reader' acting as 'unrelated_reader'")

        def test_refuses_a_superuser_session_acting_as_the_role(self):
            # SET ROLE from a superuser: current_user is the role, but the session could RESET ROLE.
            self.refused(make_conninfo(self.cluster.admin_dsn, options=f'-c role={ROLE}'),
                         f"not 'cirrus_test' acting as '{ROLE}'")

        def test_refuses_the_role_with_more_or_fewer_rights(self):
            sql = self.cluster.cluster.sql
            changes = [(f'GRANT DELETE ON notifications.inbox TO {ROLE};',
                        f'REVOKE DELETE ON notifications.inbox FROM {ROLE};', 'notifications.inbox'),
                       (f'GRANT UPDATE (recipient_id) ON notifications.requests TO {ROLE};',
                        f'REVOKE UPDATE (recipient_id) ON notifications.requests FROM {ROLE};', 'notifications.requests'),
                       (f'REVOKE UPDATE (published_at) ON notifications.outbox FROM {ROLE};',
                        f'GRANT UPDATE (published_at) ON notifications.outbox TO {ROLE};', 'notifications.outbox'),
                       (f'GRANT SELECT ON notifications.quarantine TO {ROLE};',
                        f'REVOKE SELECT ON notifications.quarantine FROM {ROLE};', 'notifications.quarantine')]
            for change, undo, table in changes:
                with self.subTest(change=change):
                    sql(change)
                    try:
                        self.refused(self.cluster.role_dsn, f'rights on {table} are')
                    finally:
                        sql(undo)
            self.assertEqual(self.start(self.cluster.role_dsn)['who'], ROLE)

        def test_refuses_a_role_that_can_change_its_schema(self):
            self.cluster.cluster.sql(f'GRANT CREATE ON SCHEMA notifications TO {ROLE};')
            self.addCleanup(self.cluster.cluster.sql, f'REVOKE CREATE ON SCHEMA notifications FROM {ROLE};')
            self.refused(self.cluster.role_dsn, 'can create objects')

        def test_refuses_a_database_without_the_migration(self):
            self.cluster.cluster.sql('CREATE DATABASE cirrus_unmigrated;')
            self.refused(make_conninfo(self.cluster.role_dsn, dbname='cirrus_unmigrated'), 'migrate.py apply')


if __name__ == '__main__':
    unittest.main()
