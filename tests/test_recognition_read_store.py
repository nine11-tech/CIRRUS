"""Durability/conflicts on a disposable pinned PostgreSQL; explicit integration opt-in."""
from copy import deepcopy
import json
import os
from pathlib import Path
import subprocess
import time
import tomllib
import unittest
from uuid import uuid4

from services.recognition.api import APIError
from services.recognition.read_store import PostgresResults
from services.recognition.worker import RecognitionOutput
from services.recognition.worker import RecognitionWorker, process_message, DLQ_TOPIC, DeliveryNotConfirmed
from scripts.kafka import events
from test_recognition_worker import Adapter, Broker, Message, photo_event

ROOT = Path(__file__).resolve().parents[1]


@unittest.skipUnless(os.environ.get('CIRRUS_RECOGNITION_POSTGRES_TESTS') == '1', 'disposable Docker PostgreSQL opt-in')
class RecognitionPostgresTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import psycopg
        cls.name = 'cirrus-recognition-test-' + uuid4().hex[:10]
        image = tomllib.loads((ROOT / 'infrastructure/versions.toml').read_text())['images']['postgres']['current']
        subprocess.run(['docker', 'run', '-d', '--rm', '--name', cls.name,
                        '--memory', '512m', '--cpus', '1', '-e', 'POSTGRES_HOST_AUTH_METHOD=trust',
                        '-p', '127.0.0.1::5432', image], check=True, capture_output=True)
        cls.addClassCleanup(lambda: subprocess.run(['docker', 'rm', '-f', cls.name], capture_output=True))
        address = json.loads(subprocess.check_output(['docker', 'inspect', cls.name]))[0]
        port = address['NetworkSettings']['Ports']['5432/tcp'][0]['HostPort']
        cls.dsn = f'host=127.0.0.1 port={port} user=postgres dbname=postgres connect_timeout=2'
        for _ in range(60):
            try:
                with psycopg.connect(cls.dsn) as db:
                    db.execute((ROOT / 'database/migrations/recognition/001_results.sql').read_text())
                    db.execute('CREATE ROLE recognition_reader; GRANT USAGE ON SCHEMA recognition TO recognition_reader; '
                               'GRANT SELECT ON recognition.results TO recognition_reader; '
                               'CREATE ROLE recognition_writer; GRANT USAGE ON SCHEMA recognition TO recognition_writer; '
                               'GRANT SELECT, INSERT ON recognition.results TO recognition_writer')
                break
            except psycopg.OperationalError:
                time.sleep(0.25)
        else:
            raise RuntimeError('Disposable PostgreSQL did not become ready')

    def setUp(self):
        import psycopg
        self.connect = lambda: psycopg.connect(self.dsn)
        with self.connect() as db:
            db.execute('TRUNCATE recognition.results')
        self.store = PostgresResults(self.connect)
        self.source = photo_event()
        self.output = RecognitionOutput('incomplete', [{'detection_id': 'face-0', 'assessment': 'unknown', 'candidates': []}])

    def test_restart_idempotency_and_immutable_binding(self):
        self.assertTrue(self.store.save(self.source, self.output)[0])
        restarted = PostgresResults(self.connect)
        job = restarted.discover('synthetic-session', 'synthetic-photo')
        self.assertEqual(job['status'], 'incomplete')
        self.assertEqual(restarted.get('/results/{result_id}', job['result_id'])['detections'], self.output.detections)
        self.assertFalse(restarted.save(self.source, self.output)[0])
        changed_correlation = deepcopy(self.source)
        changed_correlation['correlation_id'] = 'new-synthetic-correlation'
        self.assertFalse(restarted.save(changed_correlation, self.output)[0])
        forged = deepcopy(self.source)
        forged['payload']['snapshot_id'] = 'different-snapshot'
        with self.assertRaises(APIError):
            restarted.save(forged, self.output)
        changed_object = deepcopy(self.source)
        changed_object['payload']['object_ref']['object_id'] = 'different-object'
        with self.assertRaises(APIError):
            restarted.save(changed_object, self.output)
        self.assertEqual(restarted.discover('synthetic-session', 'synthetic-photo'), job)
        with self.connect() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM recognition.results').fetchone()[0], 1)

    def test_malformed_or_sensitive_documents_never_persist(self):
        for output in (RecognitionOutput('failed', []), RecognitionOutput('completed', [{'embedding': [0.1]}]),
                       RecognitionOutput('completed', [{'detection_id': 'd', 'assessment': 'unknown', 'candidates': []}] * 2)):
            with self.subTest(output=output), self.assertRaises(APIError):
                self.store.save(self.source, output)
        self.assertIsNone(self.store.discover('synthetic-session', 'synthetic-photo'))

    def test_reader_role_cannot_write_but_can_fetch_terminal_result(self):
        import psycopg
        self.store.save(self.source, self.output)
        reader = PostgresResults(lambda: psycopg.connect(self.dsn, options='-c role=recognition_reader'))
        self.assertEqual(reader.discover('synthetic-session', 'synthetic-photo')['status'], 'incomplete')
        with self.assertRaises(APIError) as error:
            reader.save(self.source, self.output)
        self.assertEqual(error.exception.status, 503)

    def test_worker_requires_only_select_and_insert(self):
        import psycopg
        writer = PostgresResults(lambda: psycopg.connect(self.dsn, options='-c role=recognition_writer'))
        writer.save(self.source, self.output)
        writer.save(self.source, self.output)
        self.assertEqual(writer.discover('synthetic-session', 'synthetic-photo')['status'], 'incomplete')
        with self.connect() as db:
            db.execute('SET ROLE recognition_writer')
            with self.assertRaises(psycopg.errors.InsufficientPrivilege):
                db.execute('UPDATE recognition.results SET session_id=session_id')

    def test_restarted_worker_republishes_saved_result_and_dlqs_changed_payload(self):
        def worker():
            return RecognitionWorker(Adapter(), lambda _: self.output,
                                     result_store=PostgresResults(self.connect), decoder=lambda image: image)
        def deliver(source):
            key, value = events.encode('photo.stored', source)
            broker = Broker()
            decision = process_message(worker(), broker, Message(key, value))
            return decision, broker
        first, first_broker = deliver(self.source)
        self.assertEqual(first.kind, 'completed')
        self.assertEqual(len(first_broker.committed), 1)
        repeated = deepcopy(self.source)
        repeated['correlation_id'] = 'different-correlation'
        duplicate, duplicate_broker = deliver(repeated)
        self.assertEqual(duplicate.kind, 'completed')
        self.assertEqual(duplicate_broker.published[0][0], 'recognition.completed')
        self.assertEqual(json.loads(duplicate_broker.published[0][2])['correlation_id'], self.source['correlation_id'])
        self.assertEqual(len(duplicate_broker.committed), 1)
        changed = deepcopy(self.source)
        changed['payload']['snapshot_id'] = 'different-snapshot'
        conflict, conflict_broker = deliver(changed)
        self.assertEqual(conflict.kind, 'conflict')
        self.assertEqual(conflict_broker.published[0][0], DLQ_TOPIC)
        self.assertEqual(len(conflict_broker.committed), 1)

    def test_restart_after_unconfirmed_publish_replays_persisted_result(self):
        def worker():
            return RecognitionWorker(Adapter(), lambda _: self.output,
                                     result_store=PostgresResults(self.connect), decoder=lambda image: image)
        key, value = events.encode('photo.stored', self.source)
        first_broker = Broker(confirmed=False)
        with self.assertRaises(DeliveryNotConfirmed):
            process_message(worker(), first_broker, Message(key, value))
        self.assertEqual(first_broker.committed, [])
        self.assertIsNotNone(self.store.discover('synthetic-session', 'synthetic-photo'))
        retry_broker = Broker()
        process_message(worker(), retry_broker, Message(key, value))
        self.assertEqual(retry_broker.published[0][0], 'recognition.completed')
        self.assertEqual(len(retry_broker.committed), 1)
