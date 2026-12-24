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
ENABLED = os.environ.get('CIRRUS_POSTGRES_TESTS') == '1'
PEM = '-----BEGIN CERTIFICATE-----\nc3ludGhldGlj\n-----END CERTIFICATE-----\n'


def role_sql(database):
    grants = roles.catalogue()[ROLE]
    # NOLOGIN: these tests take the role with SET ROLE (as the bootstrap user) and never log in.
    return roles.role_sql(database, ROLE, grants, roles.scram_verifier('unused-login-key-0123')) \
        + f'ALTER ROLE {ROLE} NOLOGIN;\n'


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
                                           user=env['PGUSER'])
            self.role_dsn = make_conninfo(self.admin_dsn, options=f'-c role={ROLE}')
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

        def test_starts_as_the_role_with_its_schema_only(self):
            self.assertEqual(self.start(self.cluster.role_dsn),
                             {'bootstrap': 'cirrus-kafka:9092', 'who': ROLE, 'path': 'notifications'})

        def test_refuses_a_superuser(self):
            with self.assertRaisesRegex(postgres.UnsafeDatabase, 'not a superuser'):
                self.start(self.cluster.admin_dsn)

        def test_refuses_a_role_that_can_change_its_schema(self):
            self.cluster.cluster.sql('CREATE ROLE schema_changer NOLOGIN; '
                                     'GRANT USAGE, CREATE ON SCHEMA notifications TO schema_changer;')
            self.addCleanup(self.cluster.cluster.sql, 'DROP OWNED BY schema_changer; DROP ROLE schema_changer;')
            dsn = make_conninfo(self.cluster.admin_dsn, options='-c role=schema_changer')
            with self.assertRaisesRegex(postgres.UnsafeDatabase, 'can create objects'):
                self.start(dsn)

        def test_refuses_a_database_without_the_migration(self):
            self.cluster.cluster.sql('CREATE DATABASE cirrus_unmigrated;')
            dsn = make_conninfo(self.cluster.role_dsn, dbname='cirrus_unmigrated')
            with self.assertRaisesRegex(postgres.UnsafeDatabase, 'migrate.py apply'):
                self.start(dsn)


if __name__ == '__main__':
    unittest.main()
