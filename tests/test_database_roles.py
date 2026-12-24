"""database/roles.py offline: catalogue rules, DSN parsing, the SCRAM verifier and the plan.

The PostgreSQL behaviour (logins, grants, revocation, logs) is in test_postgresql_roles.py.
"""
import base64
import hashlib
import hmac
import os
from pathlib import Path
import shutil
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'database'))
import roles  # noqa: E402

KEY = 'reader-key-0123456789abc'


def uri(scheme, user, key, rest):
    """A libpq URI with a login, assembled so this file holds no literal credential URL."""
    return f'{scheme}://' + f'{user}:{key}' + f'@{rest}'


class CatalogueTests(unittest.TestCase):
    def folder(self, files):
        path = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, path)
        for name, text in files.items():
            (path / name).write_text(text, encoding='utf-8')
        return path

    def test_repository_catalogue(self):
        found = roles.catalogue()
        self.assertEqual(sorted(found), ['attendance_api', 'attendance_finalizer', 'notifications_worker', 'recognition_api',
                                        'recognition_worker', 'students_api'])
        self.assertEqual(roles.SCHEMAS, ('attendance', 'notifications', 'recognition', 'students'))

    def test_rules(self):
        bad = {
            'foreign role': {'a_role.sql': 'GRANT SELECT ON recognition.results TO other_role;'},
            'not a grant': {'a_role.sql': 'ALTER ROLE a_role SUPERUSER;'},
            'two statements, one bad': {'a_role.sql': 'GRANT USAGE ON SCHEMA recognition TO a_role; DROP TABLE x;'},
            'grant option': {'a_role.sql': 'GRANT SELECT ON recognition.results TO a_role WITH GRANT OPTION;'},
            'all tables': {'a_role.sql': 'GRANT SELECT ON ALL TABLES IN SCHEMA recognition TO a_role;'},
            'all privileges': {'a_role.sql': 'GRANT ALL PRIVILEGES ON recognition.results TO a_role;'},
            'public schema': {'a_role.sql': 'GRANT USAGE ON SCHEMA public TO a_role;'},
            'role named like a schema': {'recognition.sql': 'GRANT USAGE ON SCHEMA recognition TO recognition;'},
            'upper-case name': {'A_role.sql': 'GRANT USAGE ON SCHEMA recognition TO A_role;'},
            'empty file': {'a_role.sql': '-- nothing\n'},
            'role membership': {'a_role.sql': 'GRANT pg_read_all_data TO a_role;'},
            'membership among grants': {'a_role.sql': 'GRANT USAGE ON SCHEMA x TO a_role;\n'
                                                      'GRANT other_role, pg_write_all_data TO a_role;'},
        }
        for name, files in bad.items():
            with self.subTest(name), self.assertRaises(roles.RoleError):
                roles.catalogue(self.folder(files))
        with self.assertRaises(roles.RoleError):
            roles.catalogue(self.folder({}))
        good = roles.catalogue(self.folder({'a_role.sql': '-- why\nGRANT USAGE ON SCHEMA x TO a_role; -- end\n'}))
        self.assertEqual(good, {'a_role': 'GRANT USAGE ON SCHEMA x TO a_role;'})


class DsnTests(unittest.TestCase):
    def test_forms(self):
        cases = {
            uri('postgresql', 'recognition_api', 'reader%2Dkey', 'db:5432/cirrus'): ('recognition_api', 'reader-key'),
            uri('postgres', 'u', 'p', 'h/d'): ('u', 'p'),
            "host=db user=recognition_api password='a b\\'c' dbname=cirrus": ('recognition_api', "a b'c"),
            'host=db user = u password=p\\ q': ('u', 'p q'),
        }
        for dsn, expected in cases.items():
            with self.subTest(dsn=dsn):
                self.assertEqual(roles.dsn_login(dsn), expected)

    def test_rejected(self):
        for dsn in ('host=db user=u', 'postgresql://u@h/d', "user=u password='open", 'not a dsn', ''):
            with self.subTest(dsn=dsn), self.assertRaises(roles.RoleError):
                roles.dsn_login(dsn)

    def test_private_file(self):
        folder = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, folder)
        path = folder / 'dsn'
        path.write_text('user=u password=p\n', encoding='utf-8')
        path.chmod(0o400)
        self.assertEqual(roles.read_private(str(path)), 'user=u password=p')
        path.chmod(0o640)
        with self.assertRaises(roles.RoleError):
            roles.read_private(str(path))
        path.chmod(0o600)
        path.write_text('user=u password=p\nuser=v password=q\n', encoding='utf-8')
        with self.assertRaises(roles.RoleError):
            roles.read_private(str(path))
        os.symlink(path, folder / 'link')
        with self.assertRaises(roles.RoleError):
            roles.read_private(str(folder / 'link'))
        with self.assertRaises(roles.RoleError):
            roles.read_private(str(folder / 'absent'))


class VerifierTests(unittest.TestCase):
    def test_shape_and_recomputation(self):
        salt = bytes(range(16))
        verifier = roles.scram_verifier(KEY, salt=salt)
        head, keys = verifier.split('$', 1)[1].split('$')
        iterations, salt64 = head.split(':')
        stored64, server64 = keys.split(':')
        self.assertEqual((int(iterations), base64.b64decode(salt64)), (4096, salt))
        salted = hashlib.pbkdf2_hmac('sha256', KEY.encode(), salt, 4096)
        client = hmac.new(salted, b'Client Key', hashlib.sha256).digest()
        self.assertEqual(base64.b64decode(stored64), hashlib.sha256(client).digest())
        self.assertEqual(base64.b64decode(server64), hmac.new(salted, b'Server Key', hashlib.sha256).digest())
        self.assertNotEqual(roles.scram_verifier(KEY), roles.scram_verifier(KEY))  # fresh salt

    def test_password_shape(self):
        for bad in ('short', 'x' * 129, 'has space 0123456789', 'quote\'0123456789ab', 'ünïcode-0123456789'):
            with self.subTest(bad=bad), self.assertRaises(roles.RoleError):
                roles.scram_verifier(bad)


class PlanTests(unittest.TestCase):
    def setUp(self):
        self.folder = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.folder)

    def dsn(self, role, user=None, key=KEY):
        path = self.folder / role
        path.write_text(f"user={user or role} password={key}\n", encoding='utf-8')
        path.chmod(0o400)
        return str(path)

    def test_plan_has_no_password_and_revokes_before_granting(self):
        catalogue = roles.catalogue()
        sql = roles.plan('cirrus', {role: self.dsn(role) for role in catalogue}, catalogue)
        self.assertNotIn(KEY, sql)
        self.assertTrue(sql.startswith('REVOKE ALL ON DATABASE cirrus FROM PUBLIC;'))
        for role in catalogue:
            block = sql[sql.index(f'CREATE ROLE {role};'):]
            self.assertLess(block.index(f'REVOKE ALL ON ALL TABLES IN SCHEMA students FROM {role};'),
                            block.index(f'TO {role};', block.index('GRANT CONNECT')))

    def test_plan_revokes_memberships_both_ways_before_granting(self):
        catalogue = roles.catalogue()
        sql = roles.plan('cirrus', {role: self.dsn(role) for role in catalogue}, catalogue)
        for role in catalogue:
            with self.subTest(role=role):
                block = sql[sql.index(f'CREATE ROLE {role};'):]
                block = block[:block.index('GRANT CONNECT')]
                members = block[block.index('DO $members$'):block.index('END $members$;')]
                # Both directions: what the role is a member of, and who is a member of it.
                self.assertIn(f"member.rolname = '{role}' OR granted.rolname = '{role}'", members)
                self.assertIn("REVOKE %I FROM %I GRANTED BY %I', m.granted, m.member, m.grantor", members)
                self.assertIn('RAISE EXCEPTION', members)
                self.assertLess(block.index('NOINHERIT'), block.index('DO $members$'))
        self.assertEqual(sql.count('DO $members$'), len(catalogue))

    def test_membership_sql_quotes_the_role(self):
        sql = roles.membership_sql("o'role")
        self.assertIn("member.rolname = 'o''role'", sql)
        self.assertNotIn("= 'o'role'", sql)

    def test_plan_rejects(self):
        catalogue = roles.catalogue()
        full = {role: self.dsn(role) for role in catalogue}
        cases = {
            'missing role': {k: v for k, v in full.items() if k != 'recognition_api'},
            'unknown role': dict(full, intruder=self.dsn('intruder')),
            'user mismatch': dict(full, recognition_api=self.dsn('other', user='recognition_worker')),
        }
        for name, logins in cases.items():
            with self.subTest(name), self.assertRaises(roles.RoleError):
                roles.plan('cirrus', logins, catalogue)
        with self.assertRaises(roles.RoleError):
            roles.plan('cirrus; DROP', full, catalogue)

    def test_login_arguments(self):
        self.assertEqual(roles.parse_logins(['a_role=/x', 'b_role=/y']), {'a_role': '/x', 'b_role': '/y'})
        for bad in (['a_role'], ['a_role='], ['Bad=/x'], ['a_role=/x', 'a_role=/y']):
            with self.subTest(bad=bad), self.assertRaises(roles.RoleError):
                roles.parse_logins(bad)

    def test_check_command(self):
        self.assertEqual(roles.main(['check']), 0)


class CodeMatchesGrantsTests(unittest.TestCase):
    """Every table a service's SQL names is in that role's grants, so new SQL cannot outgrow them."""

    def test_tables(self):
        import re
        # Every Attendance module, so a new one cannot slip past (S03-01 added runtime_store.py).
        attendance = sorted(str(p.relative_to(ROOT)) for p in (ROOT / 'services/attendance').glob('*.py'))
        sources = {'attendance_api': attendance,
                   'recognition_worker': ['services/recognition/read_store.py'],
                   'recognition_api': ['services/recognition/read_store.py'],
                   'students_api': ['services/students/store.py', 'services/students/http.py'],
                   'attendance_finalizer': ['services/attendance/finalization_outbox.py']}
        catalogue = roles.catalogue()
        pattern = r'(?:FROM|INTO|UPDATE|JOIN)\s+((?:attendance|recognition|students)\.[a-z_]+)'
        for role, files in sources.items():
            named = set()
            for file in files:
                named |= set(re.findall(pattern, (ROOT / file).read_text(encoding='utf-8')))
            with self.subTest(role=role):
                self.assertTrue(named)
                self.assertEqual({t for t in named if t not in catalogue[role]}, set())

    def test_notifications_tables_and_columns(self):
        # Notifications' SQL names its tables unqualified (search_path is its schema only).
        import re
        folder = ROOT / 'services/notifications/notifications'
        # Everything the service runs: the handlers, and the store from transaction() on. The SQLite
        # schema and its migration helpers above that never run on PostgreSQL.
        text = ((folder / 'handlers.py').read_text(encoding='utf-8').split('def handle(', 1)[1]
                + (folder / 'store.py').read_text(encoding='utf-8').split('def transaction(conn)', 1)[1])
        text = text.split('def counts(conn)', 1)[0]  # tests and the broker check only, not granted
        grants = roles.catalogue()['notifications_worker']
        for verb, privilege in (('FROM|JOIN', 'SELECT'), ('INTO', 'INSERT')):
            named = set(re.findall(rf'\b(?:{verb})\s+([a-z_]+)\b', text))
            with self.subTest(privilege=privilege):
                self.assertTrue(named)
                for table in named:
                    granted = re.search(rf'GRANT [^;]*\b{privilege}\b[^;]*\bnotifications\.{table}\b', grants)
                    self.assertTrue(granted, f'{privilege} on notifications.{table} is used but not granted')
        updated = set(re.findall(r'UPDATE\s+([a-z_]+)\s+SET\s+([a-z_]+)\s*=', text))
        self.assertEqual(updated, {('requests', 'status'), ('outbox', 'published_at'), ('dead_letters', 'sent_at')})
        for table, column in updated:
            self.assertIn(f'GRANT UPDATE ({column}) ON notifications.{table}', grants)
        # Nothing the service runs deletes, and no table is granted DELETE or a whole-table UPDATE.
        self.assertNotRegex(text, r'\bDELETE\s+FROM\b')
        self.assertNotRegex(grants, r'\b(DELETE|TRUNCATE)\b|UPDATE ON')


if __name__ == '__main__':
    unittest.main()
