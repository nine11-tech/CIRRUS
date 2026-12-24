"""`python -m services.auth` and the refusals of `python -m services.students`, as real processes."""
import os
from pathlib import Path
import threading
import unittest

from services.auth.fake import MODULE as DEMO_MODULE, demo_credential
from tests.keystone_fixtures import MODULE, OTHER_MODULE, PROJECT, TEACHER, module_scopes
from tests.service_process import TRACE, ServiceProcessCase, free_port

AUTH, STUDENTS = 'services.auth', 'services.students'
DSN_VALUE = 'synthetic-dsn-value'
SCOPES = 'CIRRUS_ATTENDANCE_MODULE_SCOPES_FILE'
CREDENTIAL = 'CIRRUS_KEYSTONE_VALIDATION_CREDENTIAL_FILE'
IDENTITIES = 'CIRRUS_KEYSTONE_SERVICE_IDENTITIES_FILE'
CA = 'CIRRUS_KEYSTONE_CA_FILE'


def knows_servicefile():
    try:
        from psycopg import ProgrammingError
        from psycopg.conninfo import conninfo_to_dict
    except ImportError:
        return False     # The Students cases are skipped then.
    try:
        return 'servicefile' in conninfo_to_dict('servicefile=/x')
    except ProgrammingError:
        return False


class ServiceStartTests(ServiceProcessCase):
    def setUp(self):
        super().setUp()
        self.port = free_port()
        self.auth = {**self.settings, 'CIRRUS_AUTH_BIND_HOST': '127.0.0.1', 'CIRRUS_AUTH_PORT': str(self.port)}
        del self.auth[IDENTITIES]        # Auth gives services no rights and does not read the map.
        self.students = {**self.settings, 'CIRRUS_STUDENTS_BIND_HOST': '127.0.0.1',
                         'CIRRUS_STUDENTS_PORT': str(self.port), 'CIRRUS_STUDENTS_PROJECT_ID': PROJECT,
                         'CIRRUS_STUDENTS_DSN_FILE': self.private(
                             'dsn', 'host=127.0.0.1 port=1 dbname=synthetic-db user=synthetic password=' + DSN_VALUE)}

    def test_auth_answers_from_keystone(self):
        process = self.start(AUTH, self.auth, self.port)
        self.assertEqual(self.request(self.port, '/healthz'), (200, {'status': 'ok'}))
        self.assertEqual(self.keystone.calls, [])      # neither the start nor the probe needs Keystone
        self.assertEqual(self.request(self.port, '/healthz', method='POST', bearer='synthetic', body={})[0], 404)
        bearer = self.keystone.login()
        status, me = self.request(self.port, '/api/v1/auth/me', bearer)
        self.assertEqual((status, me), (200, {'subject_id': TEACHER, 'project_id': PROJECT, 'roles': ['teacher'],
                                              'module_ids': [MODULE]}))
        for module, allowed in ((MODULE, True), (OTHER_MODULE, False), ('synthetic-unknown-module', False)):
            self.assertEqual(self.request(self.port, '/api/v1/auth/access-checks', bearer, 'POST',
                                          {'module_id': module, 'action': 'attendance.read'}),
                             (200, {'allowed': allowed}))
        # The public demo credentials are nobody here.
        self.assertEqual(self.request(self.port, '/api/v1/auth/me', demo_credential('teacher'))[0], 401)
        self.stop_keystone()
        self.assertEqual(self.request(self.port, '/api/v1/auth/me', bearer),
                         (503, {'code': 'dependency_unavailable', 'correlation_id': TRACE}))
        self.assertEqual(self.request(self.port, '/healthz')[0], 200)
        self.assertEqual(process.terminate(), 0)
        output = process.output()
        self.assertIn('Keystone token validation failed: no response', output)
        self.assertTrue(output.rstrip().endswith('Auth stopped'), output)
        self.assert_no_secret(output)

    def test_sigterm_finishes_the_request_in_progress(self):
        process = self.start(AUTH, self.auth, self.port)
        bearer = self.keystone.login()
        entered, release, answers = threading.Event(), threading.Event(), []

        def hold(method, path):
            if path.endswith('/roles'):
                entered.set()
                release.wait(15)

        self.keystone.fault = hold
        self.addCleanup(release.set)
        client = threading.Thread(target=lambda: answers.append(self.request(self.port, '/api/v1/auth/me', bearer)))
        client.start()
        self.assertTrue(entered.wait(15))
        process.child.terminate()
        threading.Timer(1, release.set).start()
        client.join(20)
        self.assertEqual([status for status, _body in answers], [200])
        self.assertEqual(process.child.wait(20), 0)
        with self.assertRaises(OSError):
            self.request(self.port, '/healthz')

    def test_synthetic_mode_needs_the_explicit_option(self):
        fake = {'CIRRUS_AUTH_MODE': 'fake', 'CIRRUS_ENV': 'development', 'CIRRUS_DATA_MODE': 'synthetic'}
        for settings, arguments in ((fake, ()), ({**self.auth, **fake}, ()), (self.auth, ('--port', '1')),
                                    ({}, ('--synthetic',)), ({**fake, 'CIRRUS_ENV': 'production'}, ('--synthetic',)),
                                    (self.auth, ('--synthetic',))):
            with self.subTest(settings=sorted(settings), arguments=arguments):
                process = self.spawn(AUTH, settings, *arguments)
                self.assertEqual(process.child.wait(60), 2, process.output())
        process = self.start(AUTH, fake, self.port, '--synthetic', '--port', str(self.port))
        status, me = self.request(self.port, '/api/v1/auth/me', demo_credential('teacher'))
        self.assertEqual((status, me['module_ids']), (200, [DEMO_MODULE]))
        self.assertEqual(process.terminate(), 0)
        # Without the option and without settings, the real service refuses to start.
        self.assert_refused(AUTH, {}, 'CIRRUS_AUTH_BIND_HOST must be set')

    def test_every_missing_setting_stops_the_start(self):
        for module, settings in ((AUTH, self.auth), (STUDENTS, self.students)):
            for name in settings:
                for value in (None, '', ' ' + settings[name]):
                    changed = {key: item for key, item in settings.items() if key != name}
                    if value is not None:
                        changed[name] = value
                    with self.subTest(module=module, name=name, value=value):
                        self.assert_refused(module, changed, name + ' must be set', DSN_VALUE)

    def test_a_wrong_setting_stops_the_start_without_a_secret(self):
        link = Path(self.folder, 'link')
        link.symlink_to(self.settings[CREDENTIAL])
        public = Path(self.private('public.json', self.keystone.validation))
        public.chmod(0o444)
        broken = dict(self.keystone.validation, auth_url='http://identity.example/v3')
        dotted = module_scopes(MODULE, 'synthetic.module')
        shared = (
            (CREDENTIAL, str(link), 'invalid Keystone credential file'),
            (CREDENTIAL, str(public), 'invalid Keystone credential file'),
            (CREDENTIAL, self.private('broken.json', broken), 'invalid Keystone credential file'),
            (CREDENTIAL, self.keystone.validation['application_credential_secret'], 'invalid Keystone credential file'),
            (CA, self.folder + '/missing', CA),
            (CA, self.settings[SCOPES], CA),
            ('CIRRUS_KEYSTONE_SERVICE_PROJECT_ID', 'a b', 'invalid Keystone service project'),
            (SCOPES, self.private('list.json', '[]'), 'invalid Attendance module scopes file'),
            (SCOPES, self.private('dotted.json', dotted), SCOPES),
            ('CIRRUS_OBSERVABILITY_ENABLED', 'yes', 'CIRRUS_OBSERVABILITY_ENABLED'),
        )
        # Students refuses the service map first: its modules are not in an empty scopes file.
        auth = ((SCOPES, self.private('empty.json', {}), 'live validator requires module scopes'),)
        dsn, file_rule = 'CIRRUS_STUDENTS_DSN_FILE', 'must be the absolute path of a private file'
        # Some libpq versions do not know this option in a DSN and refuse the whole DSN instead.
        servicefile_rule = 'must not set servicefile' if knows_servicefile() else 'must hold a PostgreSQL DSN'
        students = (
            ('CIRRUS_STUDENTS_PROJECT_ID', 'a b', 'CIRRUS_STUDENTS_PROJECT_ID is not a valid project ID'),
            ('CIRRUS_STUDENTS_PROJECT_ID', 'synthetic-elsewhere', 'belongs to CIRRUS_STUDENTS_PROJECT_ID'),
            (IDENTITIES, self.private('no-services.json', {}), 'invalid Keystone service identities file'),
            (dsn, 'host=db password=' + DSN_VALUE, file_rule),   # the DSN itself instead of its path
            (dsn, str(link), file_rule),
            (dsn, os.path.relpath(self.settings[SCOPES]), file_rule),
            (dsn, self.private('two-lines', 'host=a\npassword=' + DSN_VALUE), 'exactly one line'),
            (dsn, self.private('blank', '\n'), 'exactly one line'),
            (dsn, self.private('not-a-dsn', DSN_VALUE), 'must hold a PostgreSQL DSN'),
            (dsn, self.private('no-host', 'dbname=b user=c password=' + DSN_VALUE), 'must set host'),
            (dsn, self.private('no-dbname', 'host=a user=c password=' + DSN_VALUE), 'must set dbname'),
            (dsn, self.private('no-user', 'host=a dbname=b password=' + DSN_VALUE), 'must set user'),
            (dsn, self.private('no-password', 'host=a dbname=b user=c'), 'must set password'),
            (dsn, self.private('only-timeout', 'connect_timeout=5'), 'must set host'),
            (dsn, self.private('has-service', 'host=a dbname=b user=c password=' + DSN_VALUE + ' service=x'),
             'must not set service'),
            (dsn, self.private('has-passfile', 'host=a dbname=b user=c password=' + DSN_VALUE + ' passfile=/x'),
             'must not set passfile'),
            ('PGPASSWORD', DSN_VALUE, 'PGPASSWORD must not be set'),
            ('PGSSLMODE', 'disable', 'PGSSLMODE must not be set'),
            ('PGSYSCONFDIR', '/synthetic', 'PGSYSCONFDIR must not be set'),
            (dsn, self.private('has-servicefile', 'host=a dbname=b user=c password=' + DSN_VALUE + ' servicefile=/x'),
             servicefile_rule),
        )
        for module, settings, prefix, more in ((AUTH, self.auth, 'CIRRUS_AUTH', auth),
                                               (STUDENTS, self.students, 'CIRRUS_STUDENTS', students)):
            ports = [(prefix + '_PORT', value, 'must be a port') for value in ('0', '65536', '+80', '8080x', '080')]
            hosts = [(prefix + '_BIND_HOST', 'a/b', 'must be a host name'),
                     (prefix + '_BIND_HOST', '192.0.2.1', 'cannot be used on this machine')]
            for name, value, expected in (*shared, *more, *ports, *hosts):
                with self.subTest(module=module, name=name, expected=expected):
                    self.assert_refused(module, {**settings, name: value}, expected, DSN_VALUE)

    def test_students_starts_without_its_database_but_is_not_ready(self):
        process = self.start(STUDENTS, self.students, self.port)
        status, body = self.request(self.port, '/healthz')
        self.assertEqual((status, body['code']), (503, 'dependency_unavailable'))
        self.assertEqual(self.request(self.port, '/api/v1/students/modules', self.keystone.login())[0], 503)
        self.assertEqual(process.terminate(), 0)
        self.assert_no_secret(process.output(), DSN_VALUE)

    def test_pgpass_and_pg_service_conf_can_never_be_used(self):
        """Every path that would let libpq fall back to .pgpass or pg_service.conf is closed
        before any connection is attempted, not merely untested."""
        home = Path(self.folder, 'fake-home')
        home.mkdir()
        pgpass = home / '.pgpass'
        pgpass.write_text('127.0.0.1:1:synthetic-db:synthetic:' + DSN_VALUE + '\n')
        pgpass.chmod(0o600)
        service_conf = home / '.pg_service.conf'
        service_conf.write_text('[synthetic]\nhost=127.0.0.1\nport=1\ndbname=synthetic-db\nuser=synthetic\n')
        # Omitting the password (so libpq would fall back to .pgpass under HOME) is refused outright.
        relies_on_pgpass = self.private('relies-on-pgpass', 'host=127.0.0.1 port=1 dbname=synthetic-db user=synthetic')
        self.assert_refused(STUDENTS, {**self.students, 'CIRRUS_STUDENTS_DSN_FILE': relies_on_pgpass, 'HOME': str(home)},
                            'must set password', DSN_VALUE)
        # Pointing PGSERVICEFILE at a real, working service file is refused: libpq reads that variable.
        via_env = self.private('via-pgservicefile', 'service=synthetic password=' + DSN_VALUE)
        self.assert_refused(STUDENTS, {**self.students, 'CIRRUS_STUDENTS_DSN_FILE': via_env,
                                       'PGSERVICEFILE': str(service_conf)},
                            'PGSERVICEFILE must not be set', DSN_VALUE)
        # Naming a service in the DSN itself (the default ~/.pg_service.conf lookup) is refused too,
        # even with every other field present and a real, working service file under HOME.
        via_default = self.private('via-default-pg-service-conf',
                                   'host=127.0.0.1 port=1 dbname=synthetic-db user=synthetic '
                                   'password=' + DSN_VALUE + ' service=synthetic')
        self.assert_refused(STUDENTS, {**self.students, 'CIRRUS_STUDENTS_DSN_FILE': via_default, 'HOME': str(home)},
                            'must not set service', DSN_VALUE)


if __name__ == '__main__':
    unittest.main()
