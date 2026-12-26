"""Focused S03-24 factory and frozen roster regressions (offline)."""
import os
from pathlib import Path
import ssl
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from scripts.kubernetes import import_demo_roster as roster
from services.attendance import runtime_factory as factory
from services.attendance.clients import RestClient


class FactoryTests(unittest.TestCase):
    def setUp(self):
        self.env = {
            'CIRRUS_ATTENDANCE_PROJECT_ID': 'synthetic-project',
            'CIRRUS_SWIFT_PROJECT_ID': 'synthetic-project',
            'CIRRUS_MAX_PHOTO_BYTES': '10485760',
            'CIRRUS_SWIFT_RETENTION_SECONDS': '60',
            'CIRRUS_UPLOAD_CONCURRENCY': '2',
            'CIRRUS_KEYSTONE_SERVICE_CREDENTIAL_FILE': '/local/service.json',
            'CIRRUS_ATTENDANCE_DEPENDENCY_CA_FILE': '/local/gateway-ca.pem',
            'CIRRUS_STUDENTS_BASE_URL': 'https://gateway/api/v1/students',
            'CIRRUS_RECOGNITION_BASE_URL': 'https://gateway/api/v1/recognition',
            'KAFKA_BOOTSTRAP_SERVERS': 'broker:9092',
            'CIRRUS_KAFKA_CA_FILE': '/local/kafka-ca.pem',
            'CIRRUS_SWIFT_CONTAINER': 'synthetic-photos',
            'CIRRUS_SWIFT_CREDENTIAL_FILE': '/local/swift.json',
            'CIRRUS_SWIFT_STORAGE_URL': 'https://swift/v1/AUTH_synthetic-project',
            'CIRRUS_SWIFT_CA_FILE': '/local/swift-ca.pem',
        }

    def test_http_wires_real_adapters_and_tls_without_finalizer_secret(self):
        producer = Mock()
        connector, writer, bearer = Mock(), Mock(), Mock()
        validator = SimpleNamespace(module_map={'synthetic-module': SimpleNamespace(project_id='synthetic-project')})
        tls = {'security.protocol': 'ssl', 'enable.ssl.certificate.verification': True}
        with patch.dict(os.environ, self.env, clear=True), \
                patch.dict(sys.modules, {'confluent_kafka': SimpleNamespace(Producer=producer)}), \
                patch.object(factory, '_database', return_value=connector) as database, \
                patch.object(factory.startup, 'keystone_validator', return_value=validator) as identity, \
                patch.object(factory, 'service_token_provider', return_value=bearer), \
                patch.object(factory, 'RestClient') as rest, \
                patch.object(factory.kafka_tls, 'client_settings', return_value=tls), \
                patch.object(factory.SwiftObjectAdapter, 'from_credential_file', return_value=writer) as swift:
            config = factory.attendance_config()
        database.assert_called_once_with('CIRRUS_DATABASE_DSN_FILE', 'attendance_api')
        identity.assert_called_once_with(factory.live_attendance_validator, 'CIRRUS_KEYSTONE_SERVICE_IDENTITIES_FILE')
        self.assertIs(config['connect'], connector)
        self.assertIs(config['upload_service'].writer, writer)
        self.assertIs(config['photo_producer'], producer.return_value)
        self.assertEqual(config['max_concurrent_uploads'], 2)
        self.assertEqual(producer.call_args.args[0]['security.protocol'], 'ssl')
        self.assertEqual(producer.call_args.args[0]['acks'], 'all')
        self.assertFalse(swift.call_args.kwargs['allow_tempauth'])
        self.assertEqual([call.args[0] for call in rest.call_args_list],
                         [self.env['CIRRUS_STUDENTS_BASE_URL'], self.env['CIRRUS_RECOGNITION_BASE_URL']])
        self.assertTrue(all(call.kwargs['cafile'] == self.env['CIRRUS_ATTENDANCE_DEPENDENCY_CA_FILE']
                            and call.args[1] is bearer for call in rest.call_args_list))

    def test_finalizer_uses_only_its_database_role_and_tls(self):
        with patch.dict(os.environ, {'CIRRUS_KAFKA_CA_FILE': '/ca', 'KAFKA_BOOTSTRAP_SERVERS': 'broker:9092'},
                        clear=True), patch.object(factory, '_database') as database, \
                patch.object(factory.kafka_tls, 'client_settings', return_value={'security.protocol': 'ssl'}), \
                patch.object(factory, 'KafkaPublisher') as publisher:
            result = factory.finalizer_config()
        database.assert_called_once_with('CIRRUS_ATTENDANCE_FINALIZER_DSN_FILE', 'attendance_finalizer')
        publisher.assert_called_once_with({'bootstrap.servers': 'broker:9092', 'security.protocol': 'ssl'})
        self.assertEqual(set(result), {'connect', 'publisher'})

    def test_database_role_and_environment_are_checked_before_connecting(self):
        parsed = {'host': 'database', 'dbname': 'cirrus', 'user': 'attendance_finalizer', 'password': 'synthetic'}
        parse = Mock(return_value=parsed)
        driver = SimpleNamespace(ProgrammingError=ValueError)
        conninfo = SimpleNamespace(conninfo_to_dict=parse)
        with patch.dict(sys.modules, {'psycopg': driver, 'psycopg.conninfo': conninfo}), \
                patch.dict(os.environ, {}, clear=True), patch.object(factory.startup, 'private_line'), \
                patch.object(factory, 'postgres_connector') as connect:
            self.assertIs(factory._database('DSN_FILE', 'attendance_finalizer'), connect.return_value)
            with self.assertRaises(factory.startup.StartupError):
                factory._database('DSN_FILE', 'attendance_api')
            parse.return_value = dict(parsed, service='forbidden')
            with self.assertRaises(factory.startup.StartupError):
                factory._database('DSN_FILE', 'attendance_finalizer')
            parse.return_value = parsed
            with patch.dict(os.environ, {'PGHOST': 'another-host'}), self.assertRaises(factory.startup.StartupError):
                factory._database('DSN_FILE', 'attendance_finalizer')
            self.assertEqual(connect.call_count, 1)

    def test_real_private_dsn_and_forbidden_options(self):
        try:
            import psycopg  # noqa: F401
        except ImportError:
            self.skipTest('psycopg is not installed')
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'dsn'
            base = 'host=localhost dbname=cirrus user=attendance_api password=synthetic'
            path.write_text(base, encoding='utf-8')
            path.chmod(0o600)
            with patch.dict(os.environ, {'DSN_FILE': str(path)}, clear=True), \
                    patch.object(factory, 'postgres_connector') as connector:
                factory._database('DSN_FILE', 'attendance_api')
                connector.assert_called_once_with(base)
                for option in ('service=bad', 'servicefile=/tmp/bad', 'passfile=/tmp/bad'):
                    path.write_text(base + ' ' + option, encoding='utf-8')
                    with self.subTest(option=option), self.assertRaises(factory.startup.StartupError):
                        factory._database('DSN_FILE', 'attendance_api')
                self.assertEqual(connector.call_count, 1)

    def test_credentials_are_rejected_before_dependencies_even_when_empty(self):
        cases = [(factory.attendance_config, 'CIRRUS_ATTENDANCE_FINALIZER_DSN_FILE')]
        cases += [(factory.finalizer_config, name) for name in (
            'CIRRUS_DATABASE_DSN_FILE', 'CIRRUS_KEYSTONE_SERVICE_CREDENTIAL_FILE',
            'CIRRUS_KEYSTONE_VALIDATION_CREDENTIAL_FILE', 'CIRRUS_KEYSTONE_OTHER_CREDENTIAL_FILE',
            'CIRRUS_SWIFT_CREDENTIAL_FILE')]
        for function, name in cases:
            for value in ('', 'sensitive-value'):
                with self.subTest(name=name, value=value), patch.dict(os.environ, {name: value}, clear=True), \
                        patch.object(factory, '_database') as database:
                    with self.assertRaises(factory.startup.StartupError) as error:
                        function()
                    self.assertNotIn('sensitive-value', str(error.exception))
                    database.assert_not_called()

    def test_missing_kafka_ca_and_wrong_dependency_origin_are_refused(self):
        with patch.dict(os.environ, {'KAFKA_BOOTSTRAP_SERVERS': 'broker:9092'}, clear=True):
            with self.assertRaises(factory.startup.StartupError):
                factory._broker()
        for origin in ('http://gateway/api/v1/students', 'https://gateway/api/v1/recognition'):
            with patch.dict(os.environ, {'CIRRUS_STUDENTS_BASE_URL': origin}, clear=True):
                with self.assertRaises(factory.startup.StartupError):
                    factory._origin('CIRRUS_STUDENTS_BASE_URL', 'students')

    def test_ca_is_used_with_verified_tls_and_http_cannot_use_it(self):
        ca = ssl.get_default_verify_paths().cafile or '/etc/ssl/certs/ca-certificates.crt'
        if not ca or not Path(ca).is_file():
            self.skipTest('system CA bundle unavailable')
        client = RestClient('https://gateway/api/v1/students', lambda: 'synthetic', cafile=ca)
        self.assertTrue(client.context.check_hostname)
        self.assertEqual(client.context.verify_mode, ssl.CERT_REQUIRED)
        with patch('services.attendance.clients.HTTPSConnection') as connection:
            response = connection.return_value.getresponse.return_value
            response.status = 200
            response.getheader.return_value = 'application/json'
            response.read.return_value = b'{}'
            self.assertEqual(client.get('/test', 'synthetic-trace'), {})
            self.assertIs(connection.call_args.kwargs['context'], client.context)
            self.assertEqual(connection.call_args.kwargs['timeout'], 5)
        with self.assertRaises(ValueError):
            RestClient('http://localhost', lambda: 'synthetic', cafile=ca, synthetic_http=True)
        with self.assertRaises(OSError):
            RestClient('https://gateway', lambda: 'synthetic', cafile='/not/a/real/certificate.pem')


class FrozenRosterTests(unittest.TestCase):
    def setUp(self):
        self.frozen = roster.fixture()
        self.current = {'snapshot_id': 'runtime-snapshot', 'module_id': self.frozen['module_id'],
                        'roster_version': 1, 'students': self.frozen['students'],
                        'official': True, 'current': True}

    def test_matching_roster_is_read_only(self):
        read, admin = Mock(), Mock()
        read.request.return_value = (200, self.current)
        self.assertEqual(roster.prepare(read, admin, self.frozen), 'runtime-snapshot')
        admin.request.assert_not_called()

    def test_wrong_order_or_name_refuses_without_mutation(self):
        read, admin = Mock(), Mock()
        read.request.return_value = (200, dict(self.current, students=list(reversed(self.frozen['students']))))
        with self.assertRaises(roster.ImportRefused):
            roster.prepare(read, admin, self.frozen)
        admin.request.assert_not_called()

    def test_absent_roster_verify_only_does_not_write(self):
        read = Mock()
        read.request.return_value = (404, None)
        with self.assertRaises(roster.ImportRefused):
            roster.prepare(read, None, self.frozen)
        read.request.assert_called_once_with('GET', '/modules/synthetic-module/rosters/current')

    def test_admin_denial_stops_without_any_further_write(self):
        read, admin = Mock(), Mock()
        read.request.return_value = (404, None)
        admin.request.return_value = (403, None)
        with self.assertRaisesRegex(roster.ImportRefused, '403'):
            roster.prepare(read, admin, self.frozen)
        self.assertEqual(admin.request.call_count, 1)

    def test_conflict_stops_without_further_writes(self):
        read, admin = Mock(), Mock()
        read.request.return_value = (404, None)
        admin.request.return_value = (409, None)
        with self.assertRaisesRegex(roster.ImportRefused, '409'):
            roster.prepare(read, admin, self.frozen)
        admin.request.assert_called_once()

    def test_fixture_checksum_refuses_modified_data(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'roster.json'
            path.write_bytes(roster.FIXTURE.read_bytes() + b' ')
            with patch.object(roster, 'FIXTURE', path), self.assertRaises(roster.ImportRefused):
                roster.fixture()

    def test_roster_client_requires_verified_https_and_timeout(self):
        ca = ssl.get_default_verify_paths().cafile or '/etc/ssl/certs/ca-certificates.crt'
        if not ca or not Path(ca).is_file():
            self.skipTest('system CA bundle unavailable')
        with self.assertRaises(roster.ImportRefused):
            roster.StudentsClient('http://gateway/api/v1/students', ca, 'synthetic')
        client = roster.StudentsClient('https://gateway/api/v1/students', ca, 'synthetic')
        self.assertTrue(client.context.check_hostname)
        self.assertEqual(client.context.verify_mode, ssl.CERT_REQUIRED)
        with patch.object(roster, 'HTTPSConnection') as connection:
            connection.return_value.getresponse.return_value.status = 404
            self.assertEqual(client.request('GET', '/test'), (404, None))
            self.assertEqual(connection.call_args.kwargs['timeout'], 10)
            self.assertIs(connection.call_args.kwargs['context'], client.context)

    def test_fresh_import_preserves_exact_order_and_verifies_read_back(self):
        read, admin = Mock(), Mock()
        read.request.side_effect = [(404, None), (200, self.current)]
        def request(method, path, body, key):
            return (200 if method == 'PUT' else 201), body
        admin.request.side_effect = request
        self.assertEqual(roster.prepare(read, admin, self.frozen), 'runtime-snapshot')
        calls = admin.request.call_args_list
        self.assertEqual(len(calls), 14)
        self.assertEqual(calls[-1].args[2]['students'], self.frozen['students'])
        self.assertEqual(calls[-1].args[2]['expected_roster_version'], 0)
        self.assertEqual(len({call.args[3] for call in calls}), 14)
        read.request.side_effect = [(404, None), (200, self.current)]
        admin.request.reset_mock()
        roster.prepare(read, admin, self.frozen)
        self.assertEqual([call.args[3] for call in calls], [call.args[3] for call in admin.request.call_args_list])
