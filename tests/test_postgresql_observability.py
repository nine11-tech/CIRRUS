"""S03-14 telemetry cannot change Students commit/rollback behavior, real temporary PG."""
import json
import threading
from unittest.mock import patch

import test_postgresql_students as fixtures
from services.observability.collector import Collector
from services.observability.telemetry import Telemetry
from services.students.http import students_server


class PostgreSQLObservabilityTests(fixtures.StudentsHTTPFixture):
    def setUp(self):
        self.collector, self.observed = Collector(), threading.Event()
        def sink(line):
            self.collector(line)
            self.observed.set()
        self.telemetry = Telemetry('students', environment='test', sink=sink)
        def instrumented(*args, **kwargs):
            return students_server(*args, **kwargs, telemetry=self.telemetry)
        with patch.object(fixtures, 'students_server', side_effect=instrumented):
            super().setUp()

    def test_commit(self):
        student = self.students[0]
        status, payload = self.request('POST', fixtures.API_STUDENTS, body=student, key=student['student_id'])
        self.assertEqual((status, payload), (201, student))
        self.assertTrue(self.observed.wait(timeout=2))
        with self.connect() as db:
            row = db.execute('SELECT student_id FROM students.students WHERE student_id = %s',
                             (student['student_id'],)).fetchone()
        self.assertEqual(row, {'student_id': student['student_id']})
        signal = self.collector.records()[-1]
        self.assertEqual((signal['correlation_id'], signal['http_status'], signal['outcome']),
                         (fixtures.TRACE, 201, 'success'))
        self.assertNotIn(student['student_name'], json.dumps(signal))

    def test_sink_failure(self):
        def broken(_line):
            self.observed.set()
            raise OSError('synthetic-private-detail')
        self.telemetry.sink = broken
        status, _payload = self.request('POST', fixtures.API_STUDENTS, body=self.students[0], key=self.students[0]['student_id'])
        self.assertEqual(status, 201)
        self.assertTrue(self.observed.wait(timeout=2))
        with self.connect() as db:
            self.assertEqual(db.execute('SELECT count(*) AS n FROM students.students WHERE student_id = %s',
                                         (self.students[0]['student_id'],)).fetchone()['n'], 1)
        self.assertEqual(self.collector.records(), [])

    def test_rollback(self):
        self.prepare()
        before = self.counts()
        self.cluster.sql("""CREATE FUNCTION students.reject_observability_receipt() RETURNS trigger LANGUAGE plpgsql AS $$
            BEGIN IF NEW.operation = 'createRosterSnapshot' THEN
                RAISE EXCEPTION 'synthetic-private-database-detail'; END IF; RETURN NEW; END; $$;
            CREATE TRIGGER reject_observability_receipt BEFORE INSERT ON students.mutation_receipts
            FOR EACH ROW EXECUTE FUNCTION students.reject_observability_receipt();""")
        try:
            self.observed.clear()
            status, payload = self.request('POST', self.import_path, body=self.roster())
            self.assertEqual((status, payload), (503, {'code': 'dependency_unavailable', 'correlation_id': fixtures.TRACE}))
            self.assertTrue(self.observed.wait(timeout=2))
            self.assertEqual(self.counts(), before)
            signals = self.collector.records()
            self.assertEqual(signals[-1]['outcome'], 'failure')
            self.assertNotIn('synthetic-private-database-detail', json.dumps(signals))
        finally:
            self.cluster.sql('DROP TRIGGER reject_observability_receipt ON students.mutation_receipts; '
                             'DROP FUNCTION students.reject_observability_receipt();')
