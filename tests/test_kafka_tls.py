"""services/kafka_tls.py: the Kafka client TLS settings every service merges into its clients."""
import os
import shutil
import subprocess
import tempfile
import unittest

from services import kafka_tls

try:
    import confluent_kafka
except ImportError:  # make test runs without the Kafka lock; the librdkafka case is skipped
    confluent_kafka = None


def make_ca(directory):
    """A throwaway self-signed CA, written as PEM."""
    path = os.path.join(directory, 'ca.pem')
    subprocess.run(['openssl', 'req', '-x509', '-newkey', 'rsa:2048', '-nodes', '-days', '1',
                    '-subj', '/CN=cirrus-kafka-test-ca', '-keyout', os.path.join(directory, 'ca.key'),
                    '-out', path], check=True, capture_output=True)
    return path


@unittest.skipIf(shutil.which('openssl') is None, 'openssl is required to make a test CA')
class KafkaClientSettingsTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir)
        self.ca = make_ca(self.dir)

    def settings(self, value):
        return kafka_tls.client_settings({kafka_tls.CA_FILE_NAME: value})

    def test_unset_means_plaintext_for_local_runs(self):
        self.assertEqual(kafka_tls.client_settings({}), {})

    def test_a_ca_file_turns_on_verified_tls(self):
        self.assertEqual(self.settings(self.ca), {
            'security.protocol': 'ssl',
            'ssl.ca.location': self.ca,
            'enable.ssl.certificate.verification': True,
            'ssl.endpoint.identification.algorithm': 'https',
        })

    def test_reads_the_process_environment_by_default(self):
        old = os.environ.get(kafka_tls.CA_FILE_NAME)
        os.environ[kafka_tls.CA_FILE_NAME] = self.ca
        try:
            self.assertEqual(kafka_tls.client_settings()['ssl.ca.location'], self.ca)
        finally:
            if old is None:
                del os.environ[kafka_tls.CA_FILE_NAME]
            else:
                os.environ[kafka_tls.CA_FILE_NAME] = old

    def test_a_link_to_the_bundle_is_accepted_as_a_configmap_serves_it(self):
        link = os.path.join(self.dir, 'served.pem')
        os.symlink(self.ca, link)
        self.assertEqual(self.settings(link)['ssl.ca.location'], link)

    def test_unusable_settings_fail_closed(self):
        empty = os.path.join(self.dir, 'empty.pem')
        open(empty, 'w').close()
        not_pem = os.path.join(self.dir, 'not.pem')
        with open(not_pem, 'w') as stream:
            stream.write('not a certificate\n')
        key_only = os.path.join(self.dir, 'ca.key')
        huge = os.path.join(self.dir, 'huge.pem')
        with open(self.ca, 'rb') as source, open(huge, 'wb') as stream:
            stream.write(source.read() + b'#' * kafka_tls.MAX_CA_BYTES)
        cases = {
            'empty value': '',
            'relative path': 'ca.pem',
            'surrounding space': ' ' + self.ca,
            'control character': self.ca + '\n',
            'missing file': os.path.join(self.dir, 'missing.pem'),
            'directory': self.dir,
            'empty file': empty,
            'no certificate': not_pem,
            'private key only': key_only,
            'over the size limit': huge,
        }
        for name, value in cases.items():
            with self.subTest(name), self.assertRaises(ValueError) as caught:
                self.settings(value)
            self.assertIn(kafka_tls.CA_FILE_NAME, str(caught.exception))

    @unittest.skipIf(confluent_kafka is None, 'confluent-kafka is not installed')
    def test_librdkafka_accepts_the_settings(self):
        # librdkafka loads the CA when the client is created, so a key name, value or bundle it
        # rejects fails here rather than in a pod. No broker is contacted.
        config = {'bootstrap.servers': 'cirrus-kafka.invalid:9092', 'log_level': 0, **self.settings(self.ca)}
        confluent_kafka.Producer(config).flush(0)
        consumer = confluent_kafka.Consumer({**config, 'group.id': 'kafka-tls-test'})
        consumer.close()


ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
# Service files that build Kafka clients without the shared settings, and why.
NOT_DEPLOYED = {
    'services/notifications/broker_check.py': 'drives its own plaintext test broker (make kafka-check); never deployed',
}


class EveryServiceClientUsesTheSettingsTests(unittest.TestCase):
    def test_each_service_file_that_configures_a_client_merges_them(self):
        found = []
        for directory, _dirs, files in os.walk(os.path.join(ROOT, 'services')):
            for name in files:
                if not name.endswith('.py'):
                    continue
                path = os.path.join(directory, name)
                relative = os.path.relpath(path, ROOT).replace(os.sep, '/')
                with open(path, encoding='utf-8') as stream:
                    text = stream.read()
                if 'bootstrap.servers' in text or 'Producer(' in text or 'Consumer(' in text:
                    found.append(relative)
                    if relative not in NOT_DEPLOYED:
                        with self.subTest(relative):
                            self.assertIn('kafka_tls.client_settings()', text)
        # The scan must see the known clients, or it proves nothing.
        for expected in ('services/attendance/__main__.py', 'services/attendance/finalization_outbox.py',
                         'services/recognition/consumer.py', 'services/notifications/notifications/runner.py'):
            self.assertIn(expected, found)
        for exempt in NOT_DEPLOYED:
            self.assertIn(exempt, found, f'{exempt} no longer builds a client; drop its exemption')


@unittest.skipIf(shutil.which('openssl') is None, 'openssl is required to make a test CA')
class ServiceClientConfigTests(unittest.TestCase):
    """Each deployed client's config carries the TLS settings when CIRRUS_KAFKA_CA_FILE is set."""

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir)
        self.ca = make_ca(self.dir)
        old = os.environ.get(kafka_tls.CA_FILE_NAME)
        os.environ[kafka_tls.CA_FILE_NAME] = self.ca
        self.addCleanup(lambda: os.environ.pop(kafka_tls.CA_FILE_NAME) if old is None
                        else os.environ.__setitem__(kafka_tls.CA_FILE_NAME, old))
        self.expected = kafka_tls.client_settings()

    def assertCarries(self, config):
        for key, value in self.expected.items():
            self.assertEqual(config.get(key), value, key)

    def test_recognition_consumer_and_producer(self):
        from services.recognition import consumer
        self.assertCarries(consumer.consumer_config('cirrus-kafka:9092'))
        self.assertCarries(consumer.producer_config('cirrus-kafka:9092'))

    def test_notifications_producer_and_consumer(self):
        from services.notifications.notifications import runner
        seen = []

        class FakeKafka:
            OFFSET_BEGINNING = -2

            @staticmethod
            def Producer(config):
                seen.append(config)

            @staticmethod
            def Consumer(config):
                seen.append(config)
                return self

        runner.producer(FakeKafka, 'cirrus-kafka:9092')
        try:
            runner.consumer(FakeKafka, 'cirrus-kafka:9092', 'cirrus-test')
        except Exception:  # the fake does not subscribe; only its config matters here
            pass
        self.assertEqual(len(seen), 2)
        for config in seen:
            self.assertCarries(config)

    def test_attendance_finalization_publisher_cannot_turn_tls_off(self):
        import sys
        import types
        from services.attendance import finalization_outbox
        seen = []
        fake = types.ModuleType('confluent_kafka')
        fake.Producer = lambda config: seen.append(config)
        real = sys.modules.get('confluent_kafka')
        sys.modules['confluent_kafka'] = fake
        try:
            finalization_outbox.KafkaPublisher({'bootstrap.servers': 'cirrus-kafka:9092',
                                                'security.protocol': 'plaintext'})
        finally:
            if real is None:
                del sys.modules['confluent_kafka']
            else:
                sys.modules['confluent_kafka'] = real
        self.assertCarries(seen[0])


if __name__ == '__main__':
    unittest.main()
