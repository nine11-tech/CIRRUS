"""PostgreSQL persistence for Students. The caller owns the request transaction."""
from datetime import timezone
from hashlib import sha256
import json
from uuid import uuid4


class ServiceError(Exception):
    def __init__(self, status):
        self.status = status


def postgres_connector(dsn):
    """Build a connection factory for a configured Students-owned database."""
    from psycopg import IsolationLevel, connect
    from psycopg.rows import dict_row

    def open_connection():
        db = connect(dsn, row_factory=dict_row, connect_timeout=5)
        db.isolation_level = IsolationLevel.READ_COMMITTED
        return db

    return open_connection


def required(row):
    if row is None:
        raise ServiceError(404)
    return row


def module(db, module_id, *, lock=False):
    query = 'SELECT module_id, module_name FROM students.modules WHERE module_id = %s'
    return required(db.execute(query + (' FOR UPDATE' if lock else ''), (module_id,)).fetchone())


def list_modules(db, module_ids):
    return db.execute(
        'SELECT module_id, module_name FROM students.modules WHERE module_id = ANY(%s) '
        'ORDER BY module_id LIMIT 1000', (module_ids,),
    ).fetchall()


def visible_student(db, student_id, module_ids):
    return required(db.execute(
        'SELECT student_id, student_name FROM students.students AS student WHERE student_id = %s '
        'AND EXISTS (SELECT 1 FROM students.enrollments AS enrollment '
        "WHERE enrollment.student_id = student.student_id AND module_id = ANY(%s) AND state = 'enrolled')",
        (student_id, module_ids),
    ).fetchone())


def student(db, student_id):
    return required(db.execute(
        'SELECT student_id, student_name FROM students.students WHERE student_id = %s', (student_id,),
    ).fetchone())


def snapshot_module(db, snapshot_id):
    return required(db.execute(
        'SELECT module_id FROM students.roster_snapshots WHERE snapshot_id = %s', (snapshot_id,),
    ).fetchone())['module_id']


def snapshot(db, snapshot_id):
    header = required(db.execute(
        'SELECT module_id, snapshot_id, roster_version, source_id, captured_at '
        'FROM students.roster_snapshots WHERE snapshot_id = %s', (snapshot_id,),
    ).fetchone())
    header['captured_at'] = header['captured_at'].astimezone(timezone.utc).isoformat().replace('+00:00', 'Z')
    header['students'] = db.execute(
        'SELECT student_id, student_name FROM students.roster_rows WHERE snapshot_id = %s ORDER BY roster_position',
        (snapshot_id,),
    ).fetchall()
    return header


def current_snapshot_id(db, module_id):
    return db.execute(
        'SELECT snapshot_id, roster_version FROM students.roster_snapshots WHERE module_id = %s '
        'ORDER BY roster_version DESC LIMIT 1', (module_id,),
    ).fetchone()


def create_student(db, body):
    row = db.execute(
        'INSERT INTO students.students (student_id, student_name) VALUES (%s, %s) ON CONFLICT DO NOTHING '
        'RETURNING student_id, student_name', (body['student_id'], body['student_name']),
    ).fetchone()
    if row is None:
        raise ServiceError(409)
    return row['student_id']


def create_module(db, body):
    row = db.execute(
        'INSERT INTO students.modules (module_id, module_name) VALUES (%s, %s) ON CONFLICT DO NOTHING '
        'RETURNING module_id, module_name', (body['module_id'], body['module_name']),
    ).fetchone()
    if row is None:
        raise ServiceError(409)
    return row['module_id']


def set_enrollment(db, module_id, student_id, state):
    # Take the same module lock as import so enrollment checks and roster publication serialize.
    module(db, module_id, lock=True)
    student(db, student_id)
    db.execute(
        'INSERT INTO students.enrollments (module_id, student_id, state) VALUES (%s, %s, %s) '
        'ON CONFLICT (module_id, student_id) DO UPDATE SET state = EXCLUDED.state, updated_at = CURRENT_TIMESTAMP '
        'WHERE students.enrollments.state IS DISTINCT FROM EXCLUDED.state', (module_id, student_id, state),
    )
    return state


def import_snapshot(db, module_id, body, subject_id, correlation_id):
    rows = body['students']
    student_ids = [row['student_id'] for row in rows]
    if len(student_ids) != len(set(student_ids)):
        raise ServiceError(422)
    module(db, module_id, lock=True)
    current = current_snapshot_id(db, module_id)
    version = current['roster_version'] if current else 0
    if version != body['expected_roster_version']:
        raise ServiceError(412)
    if version == 2_147_483_647:
        raise ServiceError(409)

    enrolled = db.execute(
        'SELECT student_id FROM students.enrollments '
        "WHERE module_id = %s AND student_id = ANY(%s) AND state = 'enrolled'",
        (module_id, student_ids),
    ).fetchall()
    if len(enrolled) != len(rows):
        raise ServiceError(422)

    snapshot_id = uuid4().hex
    db.execute(
        'INSERT INTO students.roster_snapshots '
        '(snapshot_id, module_id, roster_version, source_id, captured_at, captured_by, correlation_id, row_count) '
        'VALUES (%s, %s, %s, %s, clock_timestamp(), %s, %s, %s)',
        (snapshot_id, module_id, version + 1, body['source_id'], subject_id, correlation_id, len(rows)),
    )
    with db.cursor() as cursor:
        cursor.executemany(
            'INSERT INTO students.roster_rows (snapshot_id, student_id, roster_position, student_name) '
            'VALUES (%s, %s, %s, %s)',
            [(snapshot_id, row['student_id'], position, row['student_name'])
             for position, row in enumerate(rows, 1)],
        )
    return snapshot_id


def mutate(db, scope, body, action):
    canonical = json.dumps(body, sort_keys=True, separators=(',', ':'), ensure_ascii=False)
    digest = sha256(canonical.encode()).hexdigest()
    # Serialize the idempotency scope even before its first receipt exists. Hash
    # collisions serialize unrelated keys without changing which receipt is read.
    db.execute('SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))', (json.dumps(scope),))
    receipt = db.execute(
        'SELECT request_digest, result_value FROM students.mutation_receipts '
        'WHERE (subject_id, operation, resource, idempotency_key) = (%s, %s, %s, %s)', scope,
    ).fetchone()
    if receipt is not None:
        if receipt['request_digest'] != digest:
            raise ServiceError(409)
        return receipt['result_value']

    result = action()
    db.execute(
        'INSERT INTO students.mutation_receipts '
        '(subject_id, operation, resource, idempotency_key, request_digest, result_value) '
        'VALUES (%s, %s, %s, %s, %s, %s)', (*scope, digest, result),
    )
    return result
