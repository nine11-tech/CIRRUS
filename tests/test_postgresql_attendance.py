"""Real PostgreSQL/HTTP S03-01 acceptance. Opt in with make test-postgresql."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from copy import deepcopy
from dataclasses import replace
from http.client import HTTPConnection
import json
import os
import sys
import threading
import time
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from scripts.checks.postgresql import TemporaryPostgres
from services.auth.policy import Identity
from services.attendance import runtime_store as store, finalization_outbox as outbox
from services.attendance.http import attendance_server
from tests.test_attendance_service import fixtures, FIXTURES

PROJECT = 'synthetic-project'
MODULE = 'synthetic-module'
TRACE = 'synthetic-trace'


@unittest.skipUnless(os.getenv('CIRRUS_POSTGRES_TESTS') == '1', 'PostgreSQL opt-in: make test-postgresql')
class AttendanceMigrationTests(unittest.TestCase):
    def test_additive_upgrade_rollback_on_error_and_reapply_preserve_evidence(self):
        from database import migrate
        from pathlib import Path

        with TemporaryPostgres() as cluster:
            cluster.sql('CREATE DATABASE attendance_upgrade;')
            cluster.env['PGDATABASE'] = 'attendance_upgrade'
            with patch.dict(os.environ, cluster.env, clear=True):
                self.assertEqual(migrate.MIGRATIONS[6:8],
                                 ('recognition/001_results.sql', 'attendance/003_service_runtime.sql'))
                migrate.apply('attendance_upgrade', cluster.bins['psql'], migrate.MIGRATIONS[:7])
            base = Path(__file__).parent / 'fixtures/postgresql'
            cluster.sql('BEGIN;\n' + (base / 'base.sql').read_text() + (base / 'review.sql').read_text() + 'COMMIT;')
            cluster.sql("""INSERT INTO attendance.photo_upload_requests
                (requester_id,session_id,idempotency_key,request_digest,expected_etag,photo_id,
                 container,object_id,module_id,snapshot_id,roster_version,content_type,correlation_id,
                 retention_seconds,delete_at,state,stored_at)
                VALUES ('synthetic-teacher','synthetic-session','synthetic-upload',repeat('a',64),
                 repeat('0',32),'synthetic-photo','synthetic-private','synthetic-class-object',
                 'synthetic-module','synthetic-roster',1,'image/png','synthetic-correlation',
                 60,1900000000,'stored',clock_timestamp());
                INSERT INTO attendance.outbox(event_id,photo_id,occurred_at)
                VALUES ('synthetic-photo-event','synthetic-photo','2026-01-01T09:40:00Z');""")
            history = cluster.sql('SELECT * FROM cirrus_migrations.history ORDER BY event_id;')
            decisions = cluster.sql('SELECT * FROM attendance.review_decisions ORDER BY student_id;')
            photo_before = cluster.sql('SELECT * FROM attendance.photo_upload_requests;')
            outbox_before = cluster.sql('SELECT * FROM attendance.outbox;')
            original = migrate.file_sql

            def broken(name):
                sql, checksum = original(name)
                return (sql + '\nSELECT missing_column;', checksum) if name == migrate.MIGRATIONS[7] else (sql, checksum)

            with patch.dict(os.environ, cluster.env, clear=True):
                with patch.object(migrate, 'file_sql', broken):
                    with self.assertRaisesRegex(RuntimeError, '003_service_runtime'):
                        migrate.apply('attendance_upgrade', cluster.bins['psql'])
                self.assertEqual(cluster.sql("SELECT to_regclass('attendance.finalization_outbox') IS NULL;"), 't\n')
                self.assertEqual(cluster.sql('SELECT * FROM cirrus_migrations.history ORDER BY event_id;'), history)
                migrate.apply('attendance_upgrade', cluster.bins['psql'])
                applied = cluster.sql('SELECT * FROM cirrus_migrations.history ORDER BY event_id;')
                migrate.apply('attendance_upgrade', cluster.bins['psql'])
            self.assertEqual(cluster.sql('SELECT * FROM cirrus_migrations.history ORDER BY event_id;'), applied)
            self.assertTrue(applied.startswith(history))
            self.assertEqual(cluster.sql("SELECT migration FROM cirrus_migrations.history "
                                         "WHERE operation='apply' ORDER BY event_id;").splitlines(),
                             list(migrate.MIGRATIONS))
            self.assertEqual(cluster.sql('SELECT * FROM attendance.review_decisions ORDER BY student_id;'), decisions)
            self.assertEqual(cluster.sql('SELECT * FROM attendance.photo_upload_requests;'), photo_before)
            self.assertEqual(cluster.sql('SELECT * FROM attendance.outbox;'), outbox_before)
            self.assertEqual(cluster.sql("SELECT to_regclass('attendance.finalization_outbox') IS NOT NULL;"), 't\n')
            self.assertEqual(cluster.sql('SELECT count(*) FROM attendance.selected_photos;').strip(), '0')


class Dependencies:
    def __init__(self):
        self.roster, self.record, self.review = fixtures()

    def current_roster(self, _module, _trace):
        return deepcopy(self.roster)

    def result(self, _result, _trace):
        return deepcopy(self.record)


class Validator:
    def __init__(self):
        permissions = frozenset('attendance.' + p for p in ('create', 'read', 'reconcile', 'review', 'finalize', 'export', 'upload'))
        identity = Identity('synthetic-reviewer', PROJECT, frozenset({'teacher'}), True,
                            module_permissions={MODULE: permissions})
        self.identities = {'teacher': identity, 'worker': replace(identity, human=False, roles=frozenset({'worker'})),
                           'service': replace(identity, human=False),
                           'other-module': replace(identity, module_permissions={'other': permissions}),
                           'other-project': replace(identity, project_id='other'),
                           'bad': replace(identity, human='yes')}

    def validate(self, token):
        if token == 'unavailable':
            raise RuntimeError('synthetic-secret-detail')
        return self.identities.get(token)


@unittest.skipUnless(os.getenv('CIRRUS_POSTGRES_TESTS') == '1', 'PostgreSQL opt-in: make test-postgresql')
class AttendancePostgresTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.cluster = TemporaryPostgres()
        cls.cluster.__enter__()
        cls.addClassCleanup(cls.cluster.__exit__, None, None, None)
        from psycopg.conninfo import make_conninfo
        cls.connect = staticmethod(store.postgres_connector(make_conninfo(**{
            name: cls.cluster.env[pg] for name, pg in (
                ('host', 'PGHOST'), ('port', 'PGPORT'), ('user', 'PGUSER'), ('dbname', 'PGDATABASE'))})))

    def setUp(self):
        self.dependencies = Dependencies()
        self.validator = Validator()
        self.opened = []

        def connect():
            db = self.connect()
            self.opened.append(db)
            return db

        self.server = attendance_server(('127.0.0.1', 0), connect, self.validator, self.dependencies, project_id=PROJECT)
        thread = threading.Thread(target=self.server.serve_forever, kwargs={'poll_interval': 0.01}, daemon=True)
        thread.start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(thread.join)
        self.addCleanup(self.server.shutdown)
        # Result IDs are globally immutable. Give each synthetic test its own identity.
        suffix = self._testMethodName.removeprefix('test_')[:24]
        self.dependencies.record['result_id'] = 'result-' + suffix
        self.dependencies.review['recognition_result_id'] = self.dependencies.record['result_id']
        body = {k: self.dependencies.roster[k] for k in ('module_id', 'snapshot_id', 'roster_version')}
        status, payload = self.request('POST', '/sessions', body, key='create-' + suffix)
        self.assertEqual(status, 201, payload)
        self.sid = payload['session_id']
        self.path = '/sessions/' + self.sid
        self.dependencies.record['session_id'] = self.sid
        self.seed_selected_photo()

    def seed_selected_photo(self):
        photo_id = 'fixture-' + self.sid
        with self.connect() as db:
            db.execute('INSERT INTO attendance.photo_objects '
                       '(photo_id,session_id,container,object_id,etag,stored_at,stored_by,correlation_id) '
                       "VALUES (%s,%s,'synthetic-private',%s,%s,clock_timestamp(),'synthetic-teacher',%s)",
                       (photo_id, self.sid, photo_id, '0' * 32, TRACE))
            db.execute('INSERT INTO attendance.selected_photos VALUES (%s,%s)', (self.sid, photo_id))
        self.dependencies.record['photo_id'] = photo_id

    def request(self, method, path, body=None, *, actor='teacher', key='synthetic-key', headers=None):
        selected = {'X-Correlation-ID': TRACE}
        if key is not None:
            selected['Idempotency-Key'] = key
        if actor is not None:
            selected['Authorization'] = 'Bearer ' + actor
        if body is not None:
            selected['Content-Type'] = 'application/json'
            body = json.dumps(body) if not isinstance(body, bytes) else body
        selected.update(headers or {})
        with closing(HTTPConnection('127.0.0.1', self.server.server_port, timeout=20)) as connection:
            connection.request(method, '/api/v1/attendance' + path, body, selected)
            response = connection.getresponse()
            data = response.read()
            self.assertEqual(response.getheader('Cache-Control'), 'no-store')
            if response.getheader('Content-Type').startswith('text/csv'):
                self.assertEqual(response.getheader('Content-Disposition'), 'attachment; filename="attendance.csv"')
            return response.status, data.decode() if response.getheader('Content-Type').startswith('text/csv') else json.loads(data)

    def reconcile(self, revision=1, key='reconcile'):
        return self.request('POST', self.path + '/reconciliations',
                            {'recognition_result_id': self.dependencies.record['result_id'], 'expected_revision': revision}, key=key)

    def upload_photo(self, key):
        from hashlib import md5
        from services.attendance.photos import PhotoUploadService
        from infrastructure.swift.http_adapter import WireObjectRef
        from tests.test_attendance_upload import IMAGE

        class Writer:
            def upload(self, **kwargs):
                return SimpleNamespace(ref=WireObjectRef(kwargs['container'], kwargs['object_id'],
                                                        md5(kwargs['content'], usedforsecurity=False).hexdigest()),
                                       delete_at=kwargs['delete_at'])
        service = PhotoUploadService(connect=self.connect, writer=Writer(), project_id=PROJECT,
                                     container='synthetic-private', max_photo_bytes=1024 * 1024,
                                     retention_seconds=3600)
        return service.upload(self.validator.identities['teacher'], session_id=self.sid, idempotency_key=key,
                              correlation_id=TRACE, content=IMAGE, declared_type='image/png')

    def test_replaced_photo_rejects_first_result_and_old_upload_replay(self):
        a = self.upload_photo('photo-a')
        b = self.upload_photo('photo-b')
        self.dependencies.record['photo_id'] = a['photo_id']
        with self.connect() as db:
            def snapshot():
                return [db.execute('SELECT count(*) AS n FROM attendance.' + table).fetchone()['n']
                        for table in ('recognition_results', 'result_receipts', 'mutation_receipts',
                                      'audit_log', 'proposals', 'review_flags', 'finalization_outbox', 'outbox')]
            before = snapshot()
        self.assertEqual(self.reconcile(3, key='stale-a')[0], 409)
        with self.connect() as db:
            self.assertEqual([db.execute('SELECT count(*) AS n FROM attendance.' + table).fetchone()['n']
                              for table in ('recognition_results', 'result_receipts', 'mutation_receipts',
                                            'audit_log', 'proposals', 'review_flags', 'finalization_outbox', 'outbox')], before)
            self.assertEqual(db.execute('SELECT revision FROM attendance.sessions WHERE session_id=%s',
                                        (self.sid,)).fetchone()['revision'], 3)
        self.dependencies.record['photo_id'] = b['photo_id']
        self.assertEqual(self.reconcile(3, key='current-b')[0], 200)
        self.assertEqual(self.upload_photo('photo-a')['photo_id'], a['photo_id'])
        with self.connect() as db:
            self.assertEqual(db.execute('SELECT photo_id FROM attendance.selected_photos WHERE session_id=%s',
                                        (self.sid,)).fetchone()['photo_id'], b['photo_id'])
            self.assertEqual(db.execute('SELECT revision FROM attendance.sessions WHERE session_id=%s',
                                        (self.sid,)).fetchone()['revision'], 4)
        self.assertEqual(self.reconcile(3, key='current-b')[0], 200)

    def test_replayed_reconciliation_cannot_restore_replaced_photo(self):
        self.assertEqual(self.reconcile(1, key='old-reconcile')[0], 200)
        self.upload_photo('replacement')
        self.assertEqual(self.reconcile(1, key='old-reconcile')[0], 409)
        with self.connect() as db:
            self.assertIsNone(db.execute('SELECT current_result_id FROM attendance.sessions WHERE session_id=%s',
                                         (self.sid,)).fetchone()['current_result_id'])

    def test_expired_selection_cannot_reconcile_stale_result(self):
        from infrastructure.swift.retention import Policy, SwiftExpiry
        from services.attendance.retention import worker
        from tests.retention_fixtures import Clock, SwiftHTTPFake, Validator as RetentionValidator

        photo = 'synthetic-retention-' + self.sid
        with self.connect() as db:
            db.execute('INSERT INTO attendance.photo_objects '
                       '(photo_id,session_id,container,object_id,etag,stored_at,stored_by,correlation_id) '
                       "VALUES (%s,%s,'synthetic-private',%s,%s,clock_timestamp(),'synthetic-teacher',%s)",
                       (photo, self.sid, photo, '0' * 32, TRACE))
            db.execute('UPDATE attendance.selected_photos SET photo_id=%s WHERE session_id=%s', (photo, self.sid))
        clock = Clock()
        fake = SwiftHTTPFake(clock, etag='0' * 32)
        retention = worker(self.connect, SwiftExpiry(fake, container='synthetic-private', clock=clock),
                           RetentionValidator('attendance'), project_id=PROJECT,
                           worker_id='synthetic-retention-worker', policy=Policy(60),
                           data_mode='synthetic', clock=clock)
        job = retention.plan(photo, credential='synthetic-credential', correlation_id=TRACE)
        args = dict(credential='synthetic-credential', correlation_id=TRACE)
        self.assertEqual(retention.run(job, attempt_id='schedule', **args), 'schedule_verified')
        clock.value = fake.delete_at
        self.assertEqual(retention.run(job, attempt_id='cleanup', **args), 'metadata_deleted')
        self.dependencies.record['photo_id'] = photo
        self.assertEqual(self.reconcile(1, key='expired-result')[0], 409)
        with self.connect() as db:
            self.assertIsNone(db.execute('SELECT current_result_id FROM attendance.sessions WHERE session_id=%s',
                                         (self.sid,)).fetchone()['current_result_id'])

    def test_final_csv_survives_selected_photo_retention(self):
        from infrastructure.swift.retention import Policy, SwiftExpiry
        from services.attendance.retention import worker
        from tests.retention_fixtures import Clock, SwiftHTTPFake, Validator as RetentionValidator

        photo = 'synthetic-retention-' + self.sid
        with self.connect() as db:
            db.execute('INSERT INTO attendance.photo_objects '
                       '(photo_id,session_id,container,object_id,etag,stored_at,stored_by,correlation_id) '
                       "VALUES (%s,%s,'synthetic-private',%s,%s,clock_timestamp(),'synthetic-teacher',%s)",
                       (photo, self.sid, photo, '0' * 32, TRACE))
            db.execute('UPDATE attendance.selected_photos SET photo_id=%s WHERE session_id=%s', (photo, self.sid))
        self.dependencies.record['photo_id'] = photo
        self.assertEqual(self.request('POST', self.path + '/finalizations', self.final_body(), key='final-retention')[0], 201)
        before = self.request('GET', self.path + '/export')
        self.assertEqual(before[0], 200)
        clock = Clock()
        fake = SwiftHTTPFake(clock, etag='0' * 32)
        retention = worker(self.connect, SwiftExpiry(fake, container='synthetic-private', clock=clock),
                           RetentionValidator('attendance'), project_id=PROJECT,
                           worker_id='synthetic-retention-worker', policy=Policy(60),
                           data_mode='synthetic', clock=clock)
        job = retention.plan(photo, credential='synthetic-credential', correlation_id=TRACE)
        args = dict(credential='synthetic-credential', correlation_id=TRACE)
        self.assertEqual(retention.run(job, attempt_id='schedule', **args), 'schedule_verified')
        clock.value = fake.delete_at
        self.assertEqual(retention.run(job, attempt_id='cleanup', **args), 'metadata_deleted')
        self.assertEqual(self.request('GET', self.path + '/export'), before)

    def test_concurrent_retention_upload_and_reconciliation_keep_new_selection(self):
        from infrastructure.swift.retention import Policy, SwiftExpiry
        from services.attendance.retention import worker
        from tests.retention_fixtures import Clock, SwiftHTTPFake, Validator as RetentionValidator

        photo = 'synthetic-retention-' + self.sid
        with self.connect() as db:
            db.execute('INSERT INTO attendance.photo_objects '
                       '(photo_id,session_id,container,object_id,etag,stored_at,stored_by,correlation_id) '
                       "VALUES (%s,%s,'synthetic-private',%s,%s,clock_timestamp(),'synthetic-teacher',%s)",
                       (photo, self.sid, photo, '0' * 32, TRACE))
            db.execute('UPDATE attendance.selected_photos SET photo_id=%s WHERE session_id=%s', (photo, self.sid))
        self.dependencies.record['photo_id'] = photo
        clock = Clock()
        fake = SwiftHTTPFake(clock, etag='0' * 32)
        retention = worker(self.connect, SwiftExpiry(fake, container='synthetic-private', clock=clock),
                           RetentionValidator('attendance'), project_id=PROJECT,
                           worker_id='synthetic-retention-worker', policy=Policy(60),
                           data_mode='synthetic', clock=clock)
        job = retention.plan(photo, credential='synthetic-credential', correlation_id=TRACE)
        args = dict(credential='synthetic-credential', correlation_id=TRACE)
        self.assertEqual(retention.run(job, attempt_id='schedule', **args), 'schedule_verified')
        clock.value = fake.delete_at
        barrier = threading.Barrier(3)

        def run(fn):
            barrier.wait(timeout=10)
            return fn()

        with ThreadPoolExecutor(max_workers=3) as executor:
            cleanup = executor.submit(run, lambda: retention.run(job, attempt_id='cleanup', **args))
            upload = executor.submit(run, lambda: self.upload_photo('concurrent-replacement'))
            result = executor.submit(run, lambda: self.reconcile(1, key='concurrent-stale'))
            self.assertEqual(cleanup.result(), 'metadata_deleted')
            replacement = upload.result()['photo_id']
            self.assertIn(result.result()[0], (200, 409, 412))
        with self.connect() as db:
            self.assertEqual(db.execute('SELECT photo_id FROM attendance.selected_photos WHERE session_id=%s',
                                        (self.sid,)).fetchone()['photo_id'], replacement)
        self.assertIn(self.reconcile(1, key='concurrent-stale')[0], (409, 412))

    def test_failed_upload_does_not_select_reserved_photo(self):
        from services.attendance.photos import PhotoUploadService
        from services.attendance.store import ServiceError
        from tests.test_attendance_upload import IMAGE
        class Writer:
            def upload(self, **_kwargs):
                raise OSError('synthetic failure')
            def inspect(self, **_kwargs):
                return None
        service = PhotoUploadService(connect=self.connect, writer=Writer(), project_id=PROJECT,
                                     container='synthetic-private', max_photo_bytes=1024 * 1024,
                                     retention_seconds=3600)
        with self.assertRaises(ServiceError) as error:
            service.upload(self.validator.identities['teacher'], session_id=self.sid,
                           idempotency_key='failed-photo', correlation_id=TRACE,
                           content=IMAGE, declared_type='image/png')
        self.assertEqual(error.exception.status, 503)
        with self.connect() as db:
            self.assertEqual(db.execute('SELECT photo_id FROM attendance.selected_photos WHERE session_id=%s',
                                        (self.sid,)).fetchone()['photo_id'], self.dependencies.record['photo_id'])
            self.assertEqual(db.execute('SELECT revision FROM attendance.sessions WHERE session_id=%s',
                                        (self.sid,)).fetchone()['revision'], 1)

    def test_missing_and_cross_session_photo_binding_are_rejected(self):
        from psycopg import errors
        with self.connect() as db:
            db.execute('DELETE FROM attendance.selected_photos WHERE session_id=%s', (self.sid,))
            other = 'other-' + self.sid
            db.execute('INSERT INTO attendance.sessions (session_id,snapshot_id,created_by,correlation_id) '
                       'VALUES (%s,%s,%s,%s)', (other, self.dependencies.roster['snapshot_id'], 'synthetic-teacher', TRACE))
            db.execute('INSERT INTO attendance.photo_objects '
                       '(photo_id,session_id,container,object_id,etag,stored_at,stored_by,correlation_id) '
                       "VALUES (%s,%s,'synthetic-private',%s,%s,clock_timestamp(),'synthetic-teacher',%s)",
                       (other, other, other, '0' * 32, TRACE))
        self.assertEqual(self.reconcile(1, key='unbound')[0], 409)
        with self.assertRaises(errors.ForeignKeyViolation), self.connect() as db:
            db.execute('INSERT INTO attendance.selected_photos VALUES (%s,%s)', (self.sid, other))
        with self.connect() as db:
            self.assertEqual(db.execute("SELECT confdeltype FROM pg_constraint WHERE conrelid="
                                        "'attendance.selected_photos'::regclass AND contype='f' "
                                        "AND confrelid='attendance.photo_objects'::regclass").fetchone()['confdeltype'], 'c')

    def test_photo_replaced_while_result_fetch_is_in_flight(self):
        a = self.upload_photo('race-a')
        self.dependencies.record['photo_id'] = a['photo_id']
        entered, release = threading.Event(), threading.Event()
        result = deepcopy(self.dependencies.record)
        def slow(*_args):
            entered.set()
            self.assertTrue(release.wait(10))
            return result
        with patch.object(self.dependencies, 'result', side_effect=slow):
            with ThreadPoolExecutor(2) as pool:
                pending = pool.submit(self.reconcile, 2, 'race-result')
                try:
                    self.assertTrue(entered.wait(5))
                    self.upload_photo('race-b')
                finally:
                    release.set()
                self.assertIn(pending.result(timeout=10)[0], (409, 412))
        with self.connect() as db:
            self.assertIsNone(db.execute('SELECT current_result_id FROM attendance.sessions WHERE session_id=%s',
                                         (self.sid,)).fetchone()['current_result_id'])
            self.assertIsNone(db.execute('SELECT result_id FROM attendance.result_receipts WHERE result_id=%s',
                                         (result['result_id'],)).fetchone())

    def test_factory_http_automatically_dispatches_photo_and_retries_unconfirmed(self):
        from hashlib import md5
        from infrastructure.swift.http_adapter import WireObjectRef
        from services.attendance import __main__ as cli
        from services.attendance.photos import PhotoUploadService
        from tests.test_attendance_upload import IMAGE, multipart

        class Writer:
            def upload(self, **kwargs):
                return SimpleNamespace(ref=WireObjectRef(kwargs['container'], kwargs['object_id'],
                                                        md5(kwargs['content'], usedforsecurity=False).hexdigest()),
                                       delete_at=kwargs['delete_at'])
        class Producer:
            def __init__(self):
                self.confirm = False
                self.records = []
                self.pending = []
                self.flushes = 0
            def produce(self, topic, key, value, on_delivery):
                self.pending.append((topic, key, value, on_delivery))
            def flush(self, _timeout):
                self.flushes += 1
                for topic, key, value, callback in self.pending:
                    self.records.append((topic, key, json.loads(value)))
                    callback(None if self.confirm else 'unconfirmed', None)
                self.pending.clear()
                return 0

        producer = Producer()
        upload = PhotoUploadService(connect=self.connect, writer=Writer(), project_id=PROJECT,
                                    container='synthetic-private', max_photo_bytes=1024 * 1024,
                                    retention_seconds=3600)
        config = dict(connect=self.connect, validator=self.validator, dependencies=self.dependencies,
                      project_id=PROJECT, upload_service=upload, photo_producer=producer)
        ready, servers = threading.Event(), []
        def server_factory(*args, **kwargs):
            server = attendance_server(*args, **kwargs)
            servers.append(server)
            ready.set()
            return server
        with patch.object(cli, 'import_module', return_value=SimpleNamespace(config=lambda: config)), \
                patch.object(cli, 'attendance_server', side_effect=server_factory), \
                patch.object(sys, 'argv', ['attendance', '--factory', 'synthetic:config', '--port', '0']):
            thread = threading.Thread(target=cli.runtime_main)
            thread.start()
            try:
                self.assertTrue(ready.wait(5))
                content_type, body = multipart(('Content-Disposition: form-data; name="file"; filename="photo.png"\r\n'
                                                'Content-Type: image/png', IMAGE))
                with closing(HTTPConnection('127.0.0.1', servers[0].server_port, timeout=10)) as connection:
                    connection.request('POST', '/api/v1/attendance' + self.path + '/photos', body,
                                       {'Authorization': 'Bearer teacher', 'X-Correlation-ID': TRACE,
                                        'Idempotency-Key': 'factory-photo', 'Content-Type': content_type})
                    response = connection.getresponse()
                    payload = json.loads(response.read())
                    self.assertEqual(response.status, 201, payload)
                deadline = time.monotonic() + 10
                while not any(event['payload']['photo_id'] == payload['photo_id']
                              for _, _, event in producer.records) and time.monotonic() < deadline:
                    time.sleep(0.05)
                self.assertTrue(any(event['payload']['photo_id'] == payload['photo_id']
                                    for _, _, event in producer.records))
                with self.connect() as db:
                    row = db.execute('SELECT event_id,published_at FROM attendance.outbox WHERE photo_id=%s',
                                     (payload['photo_id'],)).fetchone()
                    self.assertIsNone(row['published_at'])
                producer.confirm = True
                deadline = time.monotonic() + 10
                while time.monotonic() < deadline:
                    with self.connect() as db:
                        published = db.execute('SELECT published_at FROM attendance.outbox WHERE event_id=%s',
                                               (row['event_id'],)).fetchone()['published_at']
                    if published is not None:
                        break
                    time.sleep(0.05)
                self.assertIsNotNone(published)
                records = [(topic, key, event) for topic, key, event in producer.records
                           if event['payload']['photo_id'] == payload['photo_id']]
                self.assertTrue(records)
                self.assertTrue(all(topic == 'photo.stored' and event['event_id'] == row['event_id']
                                    and event['payload']['photo_id'] == payload['photo_id']
                                    and key == payload['photo_id'].encode() for topic, key, event in records))
            finally:
                flushes_before_shutdown = producer.flushes
                if servers:
                    servers[0].shutdown()
                thread.join(timeout=15)
                self.assertFalse(thread.is_alive())
                self.assertGreater(producer.flushes, flushes_before_shutdown)

    def test_slow_recognition_does_not_block_session_read(self):
        entered, release = threading.Event(), threading.Event()
        result = deepcopy(self.dependencies.record)

        def slow_result(_result_id, _trace):
            entered.set()
            if not release.wait(10):
                raise RuntimeError('Synthetic dependency timeout')
            return result

        with patch.object(self.dependencies, 'result', side_effect=slow_result):
            with ThreadPoolExecutor(2) as pool:
                pending = pool.submit(self.reconcile)
                try:
                    self.assertTrue(entered.wait(5))
                    read = pool.submit(self.request, 'GET', self.path)
                    self.assertEqual(read.result(timeout=3)[0], 200)
                finally:
                    release.set()
                self.assertEqual(pending.result(timeout=10)[0], 200)

    def test_finalization_metadata_requires_scope_and_finalization(self):
        path = self.path + '/finalization'
        self.assertEqual(self.request('GET', path, actor='other-module')[0], 403)
        self.assertEqual(self.request('GET', path, actor=None)[0], 401)
        self.assertEqual(self.request('GET', path)[0], 409)
        status, final = self.request('POST', self.path + '/finalizations', self.final_body())
        self.assertEqual(status, 201)
        self.assertEqual(self.request('GET', path), (200, final))

    def test_slow_recognition_rechecks_revision_after_competing_result(self):
        entered, release = threading.Event(), threading.Event()
        original = deepcopy(self.dependencies.record)
        other = dict(original, result_id='synthetic-other-result')

        def result(result_id, _trace):
            if result_id == original['result_id']:
                entered.set()
                if not release.wait(10):
                    raise RuntimeError('Synthetic dependency timeout')
                return original
            return other

        body = {'recognition_result_id': other['result_id'], 'expected_revision': 1}
        with patch.object(self.dependencies, 'result', side_effect=result):
            with ThreadPoolExecutor(2) as pool:
                pending = pool.submit(self.reconcile)
                try:
                    self.assertTrue(entered.wait(5))
                    self.assertEqual(self.request('POST', self.path + '/reconciliations', body, key='winner')[0], 200)
                finally:
                    release.set()
                self.assertEqual(pending.result(timeout=10)[0], 412)

    def reviewed(self):
        status, response = self.reconcile()
        self.assertEqual(status, 200, response)
        status, response = self.request('POST', self.path + '/reviews', self.dependencies.review, key='review')
        self.assertEqual(status, 201, response)
        return response

    def final_body(self):
        review = self.reviewed()
        return dict(review_id=review['review_id'], expected_revision=review['revision'], reason='Synthetic final approval')

    def counts(self):
        with self.connect() as db:
            return tuple(db.execute('SELECT count(*) AS n FROM attendance.' + table + ' WHERE session_id=%s',
                             (self.sid,)).fetchone()['n'] for table in ('finalizations', 'finalization_outbox', 'audit_log'))

    def test_golden_export_and_replay(self):
        body = self.final_body()
        status, final = self.request('POST', self.path + '/finalizations', body, key='final')
        self.assertEqual(status, 201, final)
        export_status, exported = self.request('GET', self.path + '/export')
        self.assertEqual(export_status, 200)
        self.assertEqual(exported.encode('utf-8'), (FIXTURES / 'expected-reviewed.csv').read_bytes())
        counts = self.counts()
        self.assertEqual(self.request('POST', self.path + '/finalizations', body, key='final'), (201, final))
        self.assertEqual(self.counts(), counts)
        self.assertEqual(counts[:2], (1, 1))
        self.assertEqual(self.request('POST', self.path + '/finalizations', dict(body, reason='different'), key='final')[0], 409)
        self.assertEqual(self.request('POST', self.path + '/reconciliations',
                                      {'recognition_result_id': 'late', 'expected_revision': 3}, key='late')[0], 409)
        self.assertTrue(all(db.closed for db in self.opened))
        with self.connect() as db:
            row = db.execute('SELECT * FROM attendance.finalization_outbox WHERE session_id=%s', (self.sid,)).fetchone()
            event = store.outbox_event(db, row)
            self.assertEqual(event['payload'], final)
            self.assertNotIn('students', json.dumps(event))

    def test_missing_mutation_key_is_rejected_without_effects(self):
        before = self.counts()
        body = {'recognition_result_id': self.dependencies.record['result_id'], 'expected_revision': 1}
        self.assertEqual(self.request('POST', self.path + '/reconciliations', body, key=None)[0], 400)
        self.assertEqual(self.counts(), before)
        self.assertEqual(self.reconcile()[0], 200)

    def test_session_and_export_reads_do_not_request_mutation_lock(self):
        body = self.final_body()
        self.assertEqual(self.request('POST', self.path + '/finalizations', body, key='final')[0], 201)
        with patch.object(store, 'session', wraps=store.session) as session_lookup:
            self.assertEqual(self.request('GET', self.path)[0], 200)
            self.assertEqual(self.request('GET', self.path + '/export')[0], 200)
        self.assertGreaterEqual(session_lookup.call_count, 3)
        self.assertTrue(all(call.kwargs.get('lock') is False for call in session_lookup.call_args_list))

    def test_finalized_reconciliation_has_no_side_effects(self):
        body = self.final_body()
        self.assertEqual(self.request('POST', self.path + '/finalizations', body, key='final')[0], 201)
        export = self.request('GET', self.path + '/export')
        before = self.counts()
        with self.connect() as db:
            receipts = db.execute('SELECT count(*) AS n FROM attendance.mutation_receipts').fetchone()['n']
            session = db.execute('SELECT * FROM attendance.sessions WHERE session_id=%s', (self.sid,)).fetchone()
        late = {'recognition_result_id': self.dependencies.record['result_id'], 'expected_revision': body['expected_revision']}
        self.assertEqual(self.request('POST', self.path + '/reconciliations', late, key='late-new')[0], 409)
        self.assertEqual(self.counts(), before)
        with self.connect() as db:
            self.assertEqual(db.execute('SELECT count(*) AS n FROM attendance.mutation_receipts').fetchone()['n'], receipts)
            self.assertEqual(db.execute('SELECT * FROM attendance.sessions WHERE session_id=%s', (self.sid,)).fetchone(), session)
        self.assertEqual(self.request('GET', self.path + '/export'), export)

    def test_photo_and_finalization_outboxes_publish_independently(self):
        from services.attendance import outbox as photo_outbox

        with self.connect() as db:
            db.execute("""INSERT INTO attendance.photo_upload_requests
                (requester_id,session_id,idempotency_key,request_digest,expected_etag,photo_id,
                 container,object_id,module_id,snapshot_id,roster_version,content_type,correlation_id,
                 retention_seconds,delete_at,state,stored_at)
                VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,'stored',clock_timestamp())""",
                ('synthetic-teacher', self.sid, 'upload-key', 'a' * 64, '0' * 32, 'synthetic-photo-outbox',
                 'synthetic-private', 'synthetic-object', MODULE, self.dependencies.roster['snapshot_id'],
                 self.dependencies.roster['roster_version'], 'image/png', TRACE, 60, 1900000000))
            db.execute("INSERT INTO attendance.outbox(event_id,photo_id,occurred_at) VALUES (%s,%s,%s)",
                       ('synthetic-photo-event', 'synthetic-photo-outbox', '2026-01-01T09:40:00Z'))

        body = self.final_body()
        self.assertEqual(self.request('POST', self.path + '/finalizations', body, key='final')[0], 201)

        class PhotoProducer:
            def __init__(self):
                self.topics = []

            def produce(self, topic, *, key, value, on_delivery):
                self.topics.append(topic)
                on_delivery(None, None)

            def flush(self, _timeout):
                return 0

        class FinalPublisher:
            def __init__(self):
                self.topics = []

            def publish(self, topic, _key, _value):
                self.topics.append(topic)
                return True

        photo, final = PhotoProducer(), FinalPublisher()
        self.assertEqual(photo_outbox.publish_once(photo, self.connect), 1)
        with self.connect() as db:
            row = db.execute('SELECT delivered_at FROM attendance.finalization_outbox WHERE session_id=%s',
                             (self.sid,)).fetchone()
            self.assertIsNone(row['delivered_at'])
        self.assertTrue(outbox.dispatch_one(self.connect, final))
        self.assertEqual(photo.topics, ['photo.stored'])
        self.assertEqual(final.topics, ['attendance.generated'])
        with self.connect() as db:
            self.assertIsNotNone(db.execute('SELECT published_at FROM attendance.outbox WHERE event_id=%s',
                                            ('synthetic-photo-event',)).fetchone()['published_at'])
            self.assertIsNotNone(db.execute('SELECT delivered_at FROM attendance.finalization_outbox WHERE session_id=%s',
                                            (self.sid,)).fetchone()['delivered_at'])

    def test_upload_and_session_routes_share_one_http_server(self):
        from tests.test_attendance_upload import IMAGE, multipart

        class Upload:
            def __init__(self):
                self.calls = []

            def upload(self, identity, **kwargs):
                self.calls.append((identity, kwargs))
                return {'photo_id': 'synthetic-photo', 'state': 'stored',
                        'session_id': kwargs['session_id'], 'correlation_id': kwargs['correlation_id']}

        upload = Upload()
        server = attendance_server(('127.0.0.1', 0), self.connect, self.validator, self.dependencies,
                                   project_id=PROJECT, upload_service=upload)
        thread = threading.Thread(target=server.serve_forever, kwargs={'poll_interval': 0.01}, daemon=True)
        thread.start()
        try:
            with closing(HTTPConnection(*server.server_address, timeout=10)) as connection:
                connection.request('GET', '/api/v1/attendance' + self.path,
                                   headers={'Authorization': 'Bearer teacher', 'X-Correlation-ID': TRACE})
                response = connection.getresponse()
                self.assertEqual(response.status, 200)
                self.assertEqual(json.loads(response.read())['session_id'], self.sid)
            content_type, body = multipart(('Content-Disposition: form-data; name="file"; '
                                            'filename="synthetic.png"\r\nContent-Type: image/png', IMAGE))
            with closing(HTTPConnection(*server.server_address, timeout=10)) as connection:
                connection.request('POST', '/api/v1/attendance' + self.path + '/photos', body,
                                   {'Authorization': 'Bearer teacher', 'X-Correlation-ID': TRACE,
                                    'Idempotency-Key': 'synthetic-upload-key', 'Content-Type': content_type})
                response = connection.getresponse()
                payload = json.loads(response.read())
                self.assertEqual(response.status, 201, payload)
                self.assertEqual(payload['session_id'], self.sid)
            self.assertEqual(len(upload.calls), 1)
        finally:
            server.shutdown()
            server.server_close()
            thread.join()

    def test_concurrent_finalization(self):
        body = self.final_body()
        with ThreadPoolExecutor(2) as pool:
            results = list(pool.map(lambda key: self.request('POST', self.path + '/finalizations', body, key=key), ('one', 'two')))
        self.assertEqual(sorted(r[0] for r in results), [201, 409], results)
        self.assertEqual(self.counts()[:2], (1, 1))

    def test_drafts_stale_review_and_complete_submission(self):
        self.assertEqual(self.reconcile()[0], 200)
        partial = dict(self.dependencies.review, decisions=self.dependencies.review['decisions'][:2],
                       resolutions=self.dependencies.review['resolutions'][:2])
        status, draft = self.request('PUT', self.path + '/review-draft', partial)
        self.assertEqual(status, 200, draft)
        self.assertEqual(draft['reviewer_id'], 'synthetic-reviewer')
        self.assertEqual(self.request('GET', self.path + '/review')[1], draft)
        self.assertEqual(self.request('PUT', self.path + '/review-draft', partial), (200, draft))
        self.assertEqual(self.request('POST', self.path + '/finalizations',
                                      dict(review_id=draft['review_id'], expected_revision=3, reason='test'))[0], 409)
        self.assertEqual(self.request('POST', self.path + '/reviews', self.dependencies.review, key='stale')[0], 412)
        complete = dict(self.dependencies.review, expected_revision=3)
        status, submitted = self.request('POST', self.path + '/reviews', complete, key='complete')
        self.assertEqual(status, 201)
        with self.connect() as db:
            row = db.execute('SELECT before_review_id,after_review_id,before_revision,after_revision '
                              "FROM attendance.audit_log WHERE session_id=%s AND action='review_submitted'", (self.sid,)).fetchone()
            self.assertEqual(tuple(row.values()), (draft['review_id'], submitted['review_id'], 3, 4))
        from psycopg import errors
        with self.assertRaises(errors.CheckViolation), self.connect() as db:
            db.execute('INSERT INTO attendance.draft_decisions VALUES (%s,%s,%s,%s,%s,3,%s,%s)',
                       (draft['review_id'], self.sid, partial['recognition_result_id'], partial['snapshot_id'],
                        self.dependencies.roster['students'][2]['student_id'], 'P', 'Late append is refused'))
        self.dependencies.record['result_id'] += '-new'
        self.assertEqual(self.reconcile(4, key='new-result')[0], 200)
        self.assertEqual(self.request('GET', self.path + '/review')[1]['state'], 'stale')
        self.assertEqual(self.request('PUT', self.path + '/review-draft', partial), (200, draft))
        self.assertEqual(self.request('POST', self.path + '/reviews', dict(complete, expected_revision=5), key='old-result')[0], 409)

    def test_incomplete_decisions_flags_and_invalid_resolutions(self):
        self.assertEqual(self.reconcile()[0], 200)
        for body, expected in [
            (dict(self.dependencies.review, decisions=self.dependencies.review['decisions'][:-1]), 409),
            (dict(self.dependencies.review, resolutions=[]), 409),
            (dict(self.dependencies.review, decisions=self.dependencies.review['decisions'] * 2), 422),
            (dict(self.dependencies.review, resolutions=[{'detection_id': 'unknown', 'student_id': None, 'reason': 'Exclude'}]), 422),
            (dict(self.dependencies.review, decisions=[{'student_id': 'outsider', 'status': 'A', 'reason': 'No'}]), 422),
        ]:
            with self.subTest(body=body):
                self.assertEqual(self.request('POST', self.path + '/reviews', body)[0], expected)
        self.assertEqual(self.request('GET', self.path)[1]['revision'], 2)

    def test_zero_faces_requires_manual_verification(self):
        self.dependencies.record['detections'] = []
        self.assertEqual(self.reconcile()[0], 200)
        body = dict(self.dependencies.review, resolutions=[])
        self.assertEqual(self.request('POST', self.path + '/reviews', body)[0], 409)
        body['no_faces_reason'] = 'Synthetic roll call checked every official student'
        self.assertEqual(self.request('POST', self.path + '/reviews', body)[0], 201)

    def test_failed_and_invalid_results_preserve_current(self):
        self.assertEqual(self.reconcile()[0], 200)
        original = deepcopy(self.dependencies.record)
        for changes in ({'outcome': 'incomplete'}, {'snapshot_id': 'other'}, {'roster_version': 9},
                        {'detections': original['detections'] * 2}, {'session_id': 'other'}):
            self.dependencies.record = dict(original, result_id=original['result_id'] + '-bad', **changes)
            self.assertIn(self.reconcile(2, key='bad')[0], (409, 422))
            self.assertEqual(self.request('GET', self.path)[1]['revision'], 2)
        self.dependencies.record = original
        self.assertEqual(self.request('POST', self.path + '/reviews', self.dependencies.review)[0], 201)

    def test_authorization_on_every_operation_and_export_revocation(self):
        body = self.final_body()
        self.assertEqual(self.request('POST', self.path + '/finalizations', body)[0], 201)
        for actor, expected in [(None, 401), ('missing', 401), ('other-module', 403), ('other-project', 403),
                                ('worker', 403), ('unavailable', 503), ('bad', 503)]:
            self.assertEqual(self.request('GET', self.path + '/export', actor=actor)[0], expected)
        teacher = self.validator.identities['teacher']
        self.validator.identities['teacher'] = replace(teacher, module_permissions={MODULE: frozenset({'attendance.read'})})
        self.assertEqual(self.request('GET', self.path + '/export')[0], 403)
        self.validator.identities.pop('teacher')
        self.assertEqual(self.request('GET', self.path + '/export')[0], 401)

    def test_human_review_and_finalize_only(self):
        self.assertEqual(self.reconcile()[0], 200)
        for actor in ('worker', 'service', 'other-module'):
            self.assertEqual(self.request('POST', self.path + '/reviews', self.dependencies.review, actor=actor)[0], 403)
            self.assertEqual(self.request('PUT', self.path + '/review-draft', self.dependencies.review, actor=actor)[0], 403)
            self.assertEqual(self.request('POST', self.path + '/finalizations',
                                          dict(review_id='forged', expected_revision=2, reason='test'), actor=actor)[0], 403)

    def test_transaction_rollback_and_connection_cleanup(self):
        body = self.final_body()
        before = self.counts()
        original = store.audit

        def failing_audit(*args):
            original(*args)
            raise RuntimeError('synthetic failure after finalization and outbox insert')

        with patch.object(store, 'audit', failing_audit):
            self.assertEqual(self.request('POST', self.path + '/finalizations', body)[0], 503)
        self.assertEqual(self.counts(), before)
        self.assertTrue(all(db.closed for db in self.opened))
        self.assertEqual(self.request('POST', self.path + '/finalizations', body)[0], 201)

    def test_outbox_retry_and_crash_after_ack(self):
        self.assertEqual(self.request('POST', self.path + '/finalizations', self.final_body())[0], 201)
        # Limit dispatcher to this session without changing production queries.
        with self.connect() as db:
            db.execute("UPDATE attendance.finalization_outbox SET available_at=clock_timestamp()+interval '1 day' WHERE session_id<>%s", (self.sid,))

        class Publisher:
            records = []
            mode = 'fail'

            def publish(inner, topic, key, value):
                inner.records.append((topic, key, value))
                if inner.mode == 'crash':
                    raise KeyboardInterrupt()
                return inner.mode == 'ok'

        publisher = Publisher()
        self.assertTrue(outbox.dispatch_one(self.connect, publisher))
        self.assertFalse(outbox.dispatch_one(self.connect, publisher))
        with self.connect() as db:
            db.execute('UPDATE attendance.finalization_outbox SET available_at=clock_timestamp() WHERE session_id=%s', (self.sid,))
        publisher.mode = 'crash'
        with self.assertRaises(KeyboardInterrupt):
            outbox.dispatch_one(self.connect, publisher)
        publisher.mode = 'ok'
        self.assertTrue(outbox.dispatch_one(self.connect, publisher))
        self.assertEqual(len(publisher.records), 3)
        self.assertEqual(publisher.records[0], publisher.records[1])
        self.assertEqual(publisher.records[1], publisher.records[2])
        self.assertEqual(publisher.records[0][1], self.sid.encode())
        self.assertFalse(outbox.dispatch_one(self.connect, publisher))

    def test_headers_schema_and_photo_dependency(self):
        self.assertEqual(self.request('GET', self.path, headers={'X-Correlation-ID': 'bad trace'})[0], 400)
        self.assertEqual(self.request('POST', self.path + '/reconciliations',
                                      {'recognition_result_id': 'x', 'expected_revision': 1, 'correlation_id': 'other'})[0], 400)
        status, photos = self.request('GET', self.path + '/photos')
        self.assertEqual(status, 200)
        self.assertEqual([photo['photo_id'] for photo in photos['items']], [self.dependencies.record['photo_id']])
        self.assertEqual(self.request('POST', self.path + '/photos')[0], 503)

    def test_reviewed_evidence_and_audit_are_immutable(self):
        body = self.final_body()
        self.assertEqual(self.request('POST', self.path + '/finalizations', body)[0], 201)
        from psycopg import errors
        statements = (
            ('UPDATE attendance.roster_rows SET student_name=%s WHERE snapshot_id=%s', ('changed', 'synthetic-roster')),
            ('DELETE FROM attendance.audit_log WHERE session_id=%s', (self.sid,)),
            ('UPDATE attendance.finalizations SET reason=%s WHERE session_id=%s', ('changed', self.sid)),
            ('UPDATE attendance.finalization_outbox SET event_id=%s WHERE session_id=%s', ('changed-event', self.sid)),
            ('UPDATE attendance.sessions SET revision=revision+1 WHERE session_id=%s', (self.sid,)),
            ('TRUNCATE attendance.finalization_outbox', ()),
            ('TRUNCATE attendance.sessions CASCADE', ()),
        )
        for sql, params in statements:
            with self.subTest(sql=sql), self.assertRaises(errors.CheckViolation), self.connect() as db:
                db.execute(sql, params)
        self.assertEqual(self.counts()[:2], (1, 1))

    def test_result_identity_conflicts_and_stale_revision(self):
        self.assertEqual(self.reconcile()[0], 200)
        before = self.counts()
        self.assertEqual(self.reconcile()[0], 200)  # same idempotency key
        self.assertEqual(self.counts(), before)
        self.assertEqual(self.reconcile(key='different-key')[0], 412)
        self.assertEqual(self.reconcile(2, key='current-key')[0], 200)
        self.dependencies.record['detections'] = []
        self.assertEqual(self.reconcile(2, key='conflicting-record')[0], 409)
        self.assertEqual(self.counts(), before)

    def test_concurrent_identical_idempotency_key(self):
        body = self.final_body()
        with ThreadPoolExecutor(2) as pool:
            results = list(pool.map(lambda _: self.request('POST', self.path + '/finalizations', body, key='same'), range(2)))
        self.assertEqual(results[0][0], 201)
        self.assertEqual(results[0], results[1])
        self.assertEqual(self.counts()[:2], (1, 1))

    def test_students_rest_binding_and_superseded_roster(self):
        from services.students.http import students_server
        from services.students import store as students
        from services.attendance.clients import RestClient, Dependencies as RestDependencies
        module = 'module-rest-' + self.sid[:8]
        identity = self.validator.identities['teacher']
        self.validator.identities['teacher'] = replace(identity, module_permissions={
            **identity.module_permissions, module: identity.module_permissions[MODULE] | frozenset({'students.roster.read'})})
        with self.connect() as db:
            db.execute('SELECT students.bind_verified_actor(%s,%s)', ('synthetic-reviewer', TRACE))
            students.create_module(db, {'module_id': module, 'module_name': 'Synthetic REST module'})
            rows = []
            for number in (3, 1, 2):
                row = {'student_id': 'SYN-' + self.sid[:8] + '-' + str(number), 'student_name': 'Synthetic, "Name" ' + str(number)}
                rows.append(row)
                students.create_student(db, row)
                students.set_enrollment(db, module, row['student_id'], 'enrolled')
            snapshot_id = students.import_snapshot(db, module, {'expected_roster_version': 0, 'source_id': 'synthetic-source',
                                                               'students': rows}, 'synthetic-reviewer', TRACE)
        upstream = students_server(('127.0.0.1', 0), self.connect, self.validator, project_id=PROJECT)
        thread = threading.Thread(target=upstream.serve_forever, kwargs={'poll_interval': 0.01}, daemon=True)
        thread.start()
        self.addCleanup(upstream.server_close)
        self.addCleanup(thread.join)
        self.addCleanup(upstream.shutdown)
        client = RestClient(f'http://127.0.0.1:{upstream.server_port}/api/v1/students', lambda: 'teacher', synthetic_http=True)
        dependencies = RestDependencies(client, None)
        with patch.object(self.dependencies, 'current_roster', dependencies.current_roster):
            body = {'module_id': module, 'snapshot_id': snapshot_id, 'roster_version': 1}
            status, value = self.request('POST', '/sessions', body, key='rest-create')
            self.assertEqual(status, 201, value)
            with self.connect() as db:
                self.assertEqual(store.roster(db, snapshot_id), rows)
                db.execute('SELECT students.bind_verified_actor(%s,%s)', ('synthetic-reviewer', TRACE))
                students.import_snapshot(db, module, {'expected_roster_version': 1, 'source_id': 'synthetic-source',
                                                       'students': rows}, 'synthetic-reviewer', TRACE)
            self.assertEqual(self.request('POST', '/sessions', body, key='superseded')[0], 409)
            self.assertEqual(self.request('GET', '/sessions/' + value['session_id'])[1]['snapshot_id'], snapshot_id)

    def test_roster_failure_is_atomic(self):
        before = self.cluster.sql('SELECT count(*) FROM attendance.sessions;')
        for field, value in [('official', False), ('current', False), ('students', self.dependencies.roster['students'] * 2)]:
            original = self.dependencies.roster
            self.dependencies.roster = dict(original, **{field: value})
            body = {k: original[k] for k in ('module_id', 'snapshot_id', 'roster_version')}
            self.assertEqual(self.request('POST', '/sessions', body, key='invalid-' + field)[0], 503)
            self.dependencies.roster = original
        self.assertEqual(self.cluster.sql('SELECT count(*) FROM attendance.sessions;'), before)

    def test_outbox_process_death_releases_lock_and_preserves_event(self):
        import subprocess
        import sys

        self.assertEqual(self.request('POST', self.path + '/finalizations', self.final_body())[0], 201)
        with self.connect() as db:
            db.execute("UPDATE attendance.finalization_outbox SET available_at=clock_timestamp()+interval '1 day' WHERE session_id<>%s", (self.sid,))
            row = db.execute('SELECT * FROM attendance.finalization_outbox WHERE session_id=%s', (self.sid,)).fetchone()
            before = store.outbox_event(db, row)
        # Hard process death skips all Python transaction cleanup, like a lost worker.
        code = '''
import os
from psycopg.conninfo import make_conninfo
from services.attendance.runtime_store import postgres_connector
from services.attendance.finalization_outbox import dispatch_one
class Publisher:
    def publish(self, topic, key, value):
        os._exit(29)
dispatch_one(postgres_connector(make_conninfo()), Publisher())
'''
        result = subprocess.run([sys.executable, '-c', code], env=self.cluster.env, timeout=20)
        self.assertEqual(result.returncode, 29)
        with self.connect() as db:
            row = db.execute('SELECT * FROM attendance.finalization_outbox WHERE session_id=%s FOR UPDATE NOWAIT', (self.sid,)).fetchone()
            self.assertEqual(store.outbox_event(db, row), before)
            self.assertIsNone(row['delivered_at'])
        records = []

        class Publisher:
            def publish(self, topic, key, value):
                records.append((topic, key, json.loads(value)))
                return True

        self.assertTrue(outbox.dispatch_one(self.connect, Publisher()))
        self.assertEqual(records, [('attendance.generated', self.sid.encode(), before)])

    def test_runtime_role_has_no_students_access_and_can_finalize(self):
        from psycopg import errors, sql

        role = 'attendance_runtime_' + self.sid[:8]
        with self.connect() as db:
            db.execute(sql.SQL('CREATE ROLE {}').format(sql.Identifier(role)))
            db.execute(sql.SQL('GRANT USAGE ON SCHEMA attendance TO {}').format(sql.Identifier(role)))
            db.execute(sql.SQL('GRANT SELECT,INSERT ON ALL TABLES IN SCHEMA attendance TO {}').format(sql.Identifier(role)))
            db.execute(sql.SQL('GRANT UPDATE ON attendance.sessions TO {}').format(sql.Identifier(role)))
            db.execute(sql.SQL('GRANT UPDATE ON attendance.selected_photos TO {}').format(sql.Identifier(role)))
            db.execute(sql.SQL('GRANT UPDATE(row_count) ON attendance.roster_snapshots TO {}').format(sql.Identifier(role)))
            db.execute(sql.SQL('GRANT USAGE ON ALL SEQUENCES IN SCHEMA attendance TO {}').format(sql.Identifier(role)))
        owner_connect = self.connect

        def restricted():
            db = owner_connect()
            db.execute(sql.SQL('SET ROLE {}').format(sql.Identifier(role)))
            return db

        with self.assertRaises(errors.InsufficientPrivilege), restricted() as db:
            db.execute('SELECT * FROM students.students')
        server = attendance_server(('127.0.0.1', 0), restricted, self.validator, self.dependencies, project_id=PROJECT)
        thread = threading.Thread(target=server.serve_forever, kwargs={'poll_interval': 0.01}, daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(thread.join)
        self.addCleanup(server.shutdown)
        self.server = server
        snapshot = 'roster-role-' + self.sid[:8]
        module = 'module-role-' + self.sid[:8]
        identity = self.validator.identities['teacher']
        self.validator.identities['teacher'] = replace(identity, module_permissions={
            **identity.module_permissions, module: identity.module_permissions[MODULE]})
        self.dependencies.roster.update(module_id=module, snapshot_id=snapshot)
        body = {k: self.dependencies.roster[k] for k in ('module_id', 'snapshot_id', 'roster_version')}
        status, response = self.request('POST', '/sessions', body, key='restricted-create')
        self.assertEqual(status, 201, response)
        self.sid, self.path = response['session_id'], '/sessions/' + response['session_id']
        self.dependencies.record.update(snapshot_id=snapshot, session_id=self.sid)
        self.seed_selected_photo()
        self.dependencies.review['snapshot_id'] = snapshot
        self.assertEqual(self.request('POST', self.path + '/finalizations', self.final_body())[0], 201)
        self.assertEqual(self.request('GET', self.path + '/export'), (200, (FIXTURES / 'expected-reviewed.csv').read_text()))
