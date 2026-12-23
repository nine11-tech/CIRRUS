"""database/roles.py against an isolated PostgreSQL cluster with SCRAM logins over TCP.

The cluster is this test's own: initdb in a private folder, the bootstrap user on a private
Unix socket (trust), and service roles on 127.0.0.1 with scram-sha-256 only, so a login here
proves the verifier roles.py computed.
"""
import os
from pathlib import Path
import shlex
import shutil
import socket
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'database'))
import roles  # noqa: E402

DATABASE = 'cirrus'
KEYS = {'attendance_api': 'attendance-key-0123456789',
        'recognition_worker': 'worker-key-0123456789abc',
        'recognition_api': 'reader-key-0123456789abc'}


def free_port():
    with socket.socket() as probe:
        probe.bind(('127.0.0.1', 0))
        return probe.getsockname()[1]


@unittest.skipUnless(os.environ.get('CIRRUS_POSTGRES_TESTS') == '1', 'PostgreSQL opt-in: make test-postgresql')
class DatabaseRolesPostgresTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if os.geteuid() == 0:
            raise unittest.SkipTest('BLOCKED: run as a non-root user')
        config = shutil.which('pg_config')
        bindir = Path(subprocess.check_output([config, '--bindir'], text=True).strip()) if config else None
        cls.bins = {name: str(bindir / name) if bindir and (bindir / name).is_file() else shutil.which(name)
                    for name in ('initdb', 'pg_ctl', 'psql')}
        if not all(cls.bins.values()):
            raise unittest.SkipTest('BLOCKED: PostgreSQL tools missing')
        cls.path = Path(tempfile.mkdtemp(prefix='cirrus-roles-'))
        cls.addClassCleanup(cls.stop)
        cls.data, cls.sock, cls.log = cls.path / 'data', cls.path / 'socket', cls.path / 'server.log'
        cls.sock.mkdir(mode=0o700)
        cls.port = str(free_port())
        cls.env = {k: v for k, v in os.environ.items() if not k.startswith('PG')}
        cls.env.update(PGHOST=str(cls.sock), PGPORT=cls.port, PGUSER='cirrus_boot', PGDATABASE=DATABASE,
                       PGCONNECT_TIMEOUT='5', PGPASSFILE=str(cls.path / 'unused-passfile'))
        cls.run_bin('initdb', '-D', str(cls.data), '--username=cirrus_boot', '--auth-local=trust',
                    '--auth-host=scram-sha-256', '--encoding=UTF8', '--no-locale')
        # Every statement is logged, so the test can show no password reaches the server in clear.
        options = ['-F', '-h', '127.0.0.1', '-k', str(cls.sock), '-p', cls.port,
                   '-c', 'log_statement=all', '-c', 'password_encryption=scram-sha-256']
        cls.run_bin('pg_ctl', '-D', str(cls.data), '-l', str(cls.log), '-o', shlex.join(options),
                    '-w', '-t', '20', 'start')
        cls.run_bin('psql', '-X', '-q', '-d', 'postgres', '-c', f'CREATE DATABASE {DATABASE};')
        migrate = subprocess.run([sys.executable, '-B', str(ROOT / 'database/migrate.py'), 'apply',
                                  '--database', DATABASE], env=cls.env, text=True, capture_output=True,
                                 timeout=120)
        if migrate.returncode:
            raise RuntimeError(migrate.stderr)

    @classmethod
    def stop(cls):
        if (cls.data / 'postmaster.pid').exists():
            cls.run_bin('pg_ctl', '-D', str(cls.data), '-m', 'immediate', '-w', '-t', '20', 'stop')
        if not (cls.data / 'postmaster.pid').exists():
            shutil.rmtree(cls.path)

    @classmethod
    def run_bin(cls, name, *args, input=None, env=None):
        return subprocess.run([cls.bins[name], *args], env=env or cls.env, input=input, text=True,
                              capture_output=True, check=True, timeout=60).stdout

    def sql(self, statement):
        return self.run_bin('psql', '-X', '-qAt', '-v', 'ON_ERROR_STOP=1', input=statement).strip()

    def dsn_files(self, keys=None, users=None, mode=0o400, uri=False):
        folder = Path(tempfile.mkdtemp(dir=self.path))
        files = {}
        for role, key in (keys or KEYS).items():
            user = (users or {}).get(role, role)
            login = f'{user}:{key}'  # a libpq URI, assembled so no literal credential URL is here
            text = ('postgresql://' + login + f'@127.0.0.1:{self.port}/{DATABASE}' if uri else
                    f"host=127.0.0.1 port={self.port} dbname={DATABASE} user={user} password='{key}'")
            path = folder / role
            path.write_text(text + '\n', encoding='utf-8')
            path.chmod(mode)
            files[role] = str(path)
        return files

    def apply(self, files, folder=roles.ROLES):
        env = dict(self.env)
        old = os.environ.copy()
        os.environ.clear()
        os.environ.update(env)
        try:
            return roles.apply(DATABASE, files, psql=self.bins['psql'], folder=folder)
        finally:
            os.environ.clear()
            os.environ.update(old)

    def login(self, role, key, statement):
        """Run one statement as `role` over TCP with SCRAM. (exit status, output)."""
        env = {k: v for k, v in self.env.items() if not k.startswith('PG')}
        env.update(PGHOST='127.0.0.1', PGPORT=self.port, PGUSER=role, PGDATABASE=DATABASE, PGPASSWORD=key,
                   PGCONNECT_TIMEOUT='5', PGPASSFILE=str(self.path / 'unused-passfile'))
        result = subprocess.run([self.bins['psql'], '-X', '-qAt', '-v', 'ON_ERROR_STOP=1', '-c', statement],
                                env=env, text=True, capture_output=True, timeout=30)
        return result.returncode, (result.stdout + result.stderr).strip()

    def privileges(self, role):
        rows = self.sql(f"""
            SELECT table_schema || '.' || table_name || ':' || privilege_type
              FROM information_schema.role_table_grants WHERE grantee = '{role}'
            UNION ALL
            SELECT table_schema || '.' || table_name || '.' || column_name || ':' || privilege_type
              FROM information_schema.column_privileges WHERE grantee = '{role}'
               AND NOT EXISTS (SELECT 1 FROM information_schema.role_table_grants t
                                WHERE t.grantee = '{role}' AND t.table_schema = column_privileges.table_schema
                                  AND t.table_name = column_privileges.table_name
                                  AND t.privilege_type = column_privileges.privilege_type)
            ORDER BY 1;""")
        return set(rows.splitlines())

    # --- tests ----------------------------------------------------------------------------

    def test_roles_log_in_with_scram_and_hold_exactly_their_grants(self):
        self.assertEqual(self.apply(self.dsn_files()), sorted(KEYS))
        for role, key in KEYS.items():
            with self.subTest(role=role):
                status, output = self.login(role, key, 'SELECT current_user;')
                self.assertEqual((status, output), (0, role))
                stored = self.sql(f"SELECT rolpassword FROM pg_authid WHERE rolname = '{role}';")
                self.assertTrue(stored.startswith('SCRAM-SHA-256$4096:'))
                attrs = self.sql(f"SELECT rolsuper, rolcreatedb, rolcreaterole, rolinherit, rolreplication, "
                                 f"rolbypassrls, rolcanlogin FROM pg_roles WHERE rolname = '{role}';")
                self.assertEqual(attrs, 'f|f|f|f|f|f|t')
        self.assertEqual(self.privileges('recognition_api'), {'recognition.results:SELECT'})
        self.assertEqual(self.privileges('recognition_worker'),
                         {'recognition.results:SELECT', 'recognition.results:INSERT'})
        attendance = self.privileges('attendance_api')
        self.assertIn('attendance.sessions.revision:UPDATE', attendance)
        self.assertIn('attendance.photo_upload_requests.state:UPDATE', attendance)
        self.assertNotIn('attendance.photo_upload_requests.request_digest:UPDATE', attendance)
        self.assertNotIn('attendance.photo_upload_requests:UPDATE', attendance)
        self.assertFalse({p for p in attendance if not p.startswith('attendance.')})

    def test_what_each_role_may_and_may_not_do(self):
        self.apply(self.dsn_files())
        allowed = [('attendance_api', 'SELECT count(*) FROM attendance.sessions;'),
                   ('recognition_api', 'SELECT count(*) FROM recognition.results;'),
                   ('recognition_worker', 'SELECT count(*) FROM recognition.results;')]
        denied = [('recognition_api', 'DELETE FROM recognition.results;'),
                  ('recognition_api', 'SELECT count(*) FROM attendance.sessions;'),
                  ('recognition_worker', 'UPDATE recognition.results SET result_id = result_id;'),
                  ('recognition_worker', 'DELETE FROM recognition.results;'),
                  ('attendance_api', 'SELECT count(*) FROM recognition.results;'),
                  ('attendance_api', 'SELECT count(*) FROM students.students;'),
                  ('attendance_api', "UPDATE attendance.photo_upload_requests SET request_digest = request_digest;"),
                  ('attendance_api', 'DELETE FROM attendance.outbox;'),
                  ('attendance_api', 'CREATE TABLE public.x (i int);')]
        for role, statement in allowed:
            with self.subTest(allowed=statement, role=role):
                self.assertEqual(self.login(role, KEYS[role], statement), (0, '0'))
        for role, statement in denied:
            with self.subTest(denied=statement, role=role):
                status, output = self.login(role, KEYS[role], statement)
                self.assertNotEqual(status, 0)
                self.assertIn('permission denied', output)

    def test_rerun_rotates_passwords_and_revokes_what_is_not_granted(self):
        self.apply(self.dsn_files())
        # A privilege added by hand, outside the catalogue, is gone after the next run.
        self.sql('GRANT DELETE ON recognition.results TO recognition_api; '
                 'GRANT CREATE ON SCHEMA recognition TO recognition_api;')
        rotated = dict(KEYS, recognition_api='rotated-key-0123456789ab')
        self.apply(self.dsn_files(rotated, uri=True))
        self.assertEqual(self.privileges('recognition_api'), {'recognition.results:SELECT'})
        self.assertEqual(self.sql("SELECT has_schema_privilege('recognition_api', 'recognition', 'CREATE');"), 'f')
        self.assertNotEqual(self.login('recognition_api', KEYS['recognition_api'], 'SELECT 1;')[0], 0)
        self.assertEqual(self.login('recognition_api', rotated['recognition_api'], 'SELECT 1;'), (0, '1'))
        self.apply(self.dsn_files())  # restore for the other tests

    def test_a_grant_removed_from_the_catalogue_is_revoked(self):
        folder = Path(tempfile.mkdtemp(dir=self.path))
        for path in roles.ROLES.glob('*.sql'):
            text = path.read_text(encoding='utf-8')
            if path.stem == 'recognition_worker':
                text = text.replace('SELECT, INSERT', 'SELECT')
            (folder / path.name).write_text(text, encoding='utf-8')
        self.apply(self.dsn_files(), folder=folder)
        self.assertEqual(self.privileges('recognition_worker'), {'recognition.results:SELECT'})
        self.apply(self.dsn_files())
        self.assertIn('recognition.results:INSERT', self.privileges('recognition_worker'))

    def test_public_cannot_connect_and_unknown_roles_are_untouched(self):
        self.sql("DO $$ BEGIN IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'bystander') "
                 "THEN CREATE ROLE bystander LOGIN PASSWORD 'bystander-key-0123456'; END IF; END $$;")
        self.apply(self.dsn_files())
        self.assertEqual(self.sql(f"SELECT has_database_privilege('bystander', '{DATABASE}', 'CONNECT');"), 'f')
        self.assertEqual(self.sql("SELECT rolcanlogin FROM pg_roles WHERE rolname = 'bystander';"), 't')

    def test_bad_inputs_fail_before_anything_changes(self):
        self.apply(self.dsn_files())
        before = self.sql("SELECT rolpassword FROM pg_authid WHERE rolname = 'recognition_api';")
        cases = {
            'user mismatch': (self.dsn_files(users={'recognition_api': 'recognition_worker'}), 'DSN user'),
            'readable by others': (self.dsn_files(mode=0o644), 'owner only'),
            'missing role': ({k: v for k, v in self.dsn_files().items() if k != 'attendance_api'}, 'missing'),
            'short password': (self.dsn_files(dict(KEYS, recognition_api='short')), 'URL-safe'),
        }
        for name, (files, message) in cases.items():
            with self.subTest(name):
                with self.assertRaises(roles.RoleError) as caught:
                    self.apply(files)
                self.assertIn(message, str(caught.exception))
        self.assertEqual(self.sql("SELECT rolpassword FROM pg_authid WHERE rolname = 'recognition_api';"), before)

    def test_no_password_reaches_the_server_log(self):
        self.apply(self.dsn_files())
        log = self.log.read_text(encoding='utf-8', errors='replace')
        self.assertIn('SCRAM-SHA-256$4096:', log)  # the statements are logged...
        for key in KEYS.values():
            self.assertNotIn(key, log)  # ...with verifiers only


if __name__ == '__main__':
    unittest.main()
