"""Attendance PostgreSQL operations; the HTTP caller owns each transaction/connection."""
import csv
from datetime import datetime, timezone
import io
from uuid import uuid4

from services.auth.policy import Scope, allows
from .domain import ServiceError, check_review, digest, reconcile, verify_roster


def postgres_connector(dsn):
    from psycopg import IsolationLevel, connect
    from psycopg.rows import dict_row

    def open_connection():
        db = connect(dsn, row_factory=dict_row, connect_timeout=5,
                     options='-c statement_timeout=15000 -c lock_timeout=10000')
        db.isolation_level = IsolationLevel.READ_COMMITTED
        return db

    return open_connection


def required(row):
    if row is None:
        raise ServiceError(404)
    return row


def timestamp(db):
    return db.execute('SELECT clock_timestamp() AS now').fetchone()['now'].astimezone(timezone.utc).isoformat().replace('+00:00', 'Z')


def session(db, sid, *, lock=True):
    if not lock:
        return required(db.execute(
            'SELECT s.*, r.module_id, r.roster_version, st.state FROM attendance.sessions s '
            'JOIN attendance.roster_snapshots r USING(snapshot_id) '
            'JOIN attendance.session_states st USING(session_id) WHERE s.session_id=%s', (sid,)
        ).fetchone())
    # Always lock the parent before child operations. READ COMMITTED sees the last commit.
    row = required(db.execute('SELECT * FROM attendance.sessions WHERE session_id=%s FOR UPDATE', (sid,)).fetchone())
    snapshot = required(db.execute('SELECT * FROM attendance.roster_snapshots WHERE snapshot_id=%s',
                                   (row['snapshot_id'],)).fetchone())
    row.update(module_id=snapshot['module_id'], roster_version=snapshot['roster_version'])
    row['state'] = db.execute('SELECT state FROM attendance.session_states WHERE session_id=%s', (sid,)).fetchone()['state']
    selected = db.execute('SELECT photo_id FROM attendance.selected_photos WHERE session_id=%s FOR UPDATE', (sid,)).fetchone()
    row['current_photo_id'] = selected['photo_id'] if selected else None
    return row


def owns(identity, s):
    """A teacher acts only on sessions they created. Services are limited by their own rights."""
    return 'teacher' not in identity.roles or identity.subject_id == s['created_by']


def public_session(s):
    return {k: s[k] for k in ('session_id', 'module_id', 'snapshot_id', 'roster_version', 'state', 'revision')}


def roster(db, snapshot_id):
    return db.execute('SELECT student_id, student_name FROM attendance.roster_rows WHERE snapshot_id=%s '
                      'ORDER BY roster_position', (snapshot_id,)).fetchall()


def audit(db, sid, actor, trace, action, before, after, reason):
    # Mutations already hold the session lock; CSV export must not acquire one.
    current = session(db, sid, lock=False)
    before = before or {}
    db.execute('INSERT INTO attendance.audit_log '
               '(session_id,actor_id,correlation_id,action,before_revision,after_revision,before_state,after_state,'
               'before_review_id,after_review_id,before_result_id,after_result_id,finalization_id,reason) '
               'VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)',
               (sid, actor, trace, action, before.get('revision'), after.get('revision', current['revision']),
                before.get('state'), after.get('state', current['state']), before.get('review_id'), after.get('review_id'),
                before.get('recognition_result_id'), after.get('recognition_result_id', current['current_result_id']),
                after.get('finalization_id'), reason))


def advance(db, s, result_id=None):
    db.execute('UPDATE attendance.sessions SET revision=revision+1, current_result_id=%s WHERE session_id=%s',
               (result_id or s['current_result_id'], s['session_id']))
    s['revision'] += 1


def mutable(s, body):
    if s['state'] == 'finalized':
        raise ServiceError(409)
    if body.get('expected_revision') != s['revision']:
        raise ServiceError(412)


def review_document(db, header, version, *, draft):
    doc = {k: header[k] for k in ('review_id', 'session_id', 'snapshot_id', 'reviewer_id', 'reason')}
    saved = header['saved_at'] if draft else header['reviewed_at']
    doc.update(recognition_result_id=header['result_id'], roster_version=version,
               revision=header['session_revision'], saved_at=saved.astimezone(timezone.utc).isoformat().replace('+00:00', 'Z'),
               state='draft' if draft else 'reviewed', current_revision=header['session_revision'])
    if header['no_faces_reason']:
        doc['no_faces_reason'] = header['no_faces_reason']
    decisions, resolutions = ('draft_decisions', 'draft_resolutions') if draft else ('review_decisions', 'review_resolutions')
    order = 'entry_position' if draft else 'student_id'
    doc['decisions'] = db.execute(f'SELECT student_id,status,reason FROM attendance.{decisions} '
                                  f'WHERE review_id=%s ORDER BY {order}', (header['review_id'],)).fetchall()
    order = 'entry_position' if draft else 'detection_id'
    doc['resolutions'] = db.execute(f'SELECT detection_id,student_id,reason FROM attendance.{resolutions} '
                                    f'WHERE review_id=%s ORDER BY {order}', (header['review_id'],)).fetchall()
    return doc


def current_review(db, s):
    draft = db.execute('SELECT * FROM attendance.review_drafts WHERE session_id=%s '
                       'ORDER BY session_revision DESC LIMIT 1', (s['session_id'],)).fetchone()
    review = db.execute('SELECT * FROM attendance.reviews WHERE session_id=%s '
                        'ORDER BY session_revision DESC LIMIT 1', (s['session_id'],)).fetchone()
    if draft and (not review or draft['session_revision'] > review['session_revision']):
        doc = review_document(db, draft, s['roster_version'], draft=True)
    elif review:
        doc = review_document(db, review, s['roster_version'], draft=False)
    else:
        raise ServiceError(404)
    doc['current_revision'] = s['revision']
    if doc['revision'] != s['revision'] or doc['recognition_result_id'] != s['current_result_id']:
        doc['state'] = 'stale'
    elif s['state'] == 'finalized':
        doc['state'] = 'finalized'
    return doc


def create(db, body, actor, trace, dependencies):
    snapshot = verify_roster(dependencies.current_roster(body['module_id'], trace), body)
    # Serialize first-copy races for this snapshot, across independent sessions.
    db.execute('SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))', ('roster:' + snapshot['snapshot_id'],))
    existing = db.execute('SELECT * FROM attendance.roster_snapshots WHERE snapshot_id=%s',
                          (snapshot['snapshot_id'],)).fetchone()
    if existing:
        if (any(existing[k] != snapshot[k] for k in ('module_id', 'roster_version', 'source_id'))
                or roster(db, snapshot['snapshot_id']) != snapshot['students']
                or existing['captured_at'] != datetime.fromisoformat(snapshot['captured_at'])):
            raise ServiceError(409)
    else:
        db.execute('INSERT INTO attendance.roster_snapshots '
                   '(snapshot_id,module_id,roster_version,source_id,captured_at,copied_by,correlation_id,row_count) '
                   'VALUES (%s,%s,%s,%s,%s,%s,%s,%s)',
                   tuple(snapshot[k] for k in ('snapshot_id', 'module_id', 'roster_version', 'source_id', 'captured_at'))
                   + (actor, trace, len(snapshot['students'])))
        for position, row in enumerate(snapshot['students'], 1):
            db.execute('INSERT INTO attendance.roster_rows VALUES (%s,%s,%s,%s)',
                       (snapshot['snapshot_id'], row['student_id'], position, row['student_name']))
    sid = uuid4().hex
    db.execute('INSERT INTO attendance.sessions (session_id,snapshot_id,created_by,correlation_id) VALUES (%s,%s,%s,%s)',
               (sid, snapshot['snapshot_id'], actor, trace))
    response = public_session(session(db, sid))
    audit(db, sid, actor, trace, 'session_created', None, response, 'Verified official Students REST roster')
    return 201, response


def reconciliation(db, s, body, actor, trace, result):
    mutable(s, body)
    if result.get('result_id') != body['recognition_result_id']:
        raise ServiceError(409)
    if not s['current_photo_id'] or result.get('photo_id') != s['current_photo_id']:
        raise ServiceError(409)
    rows, flags = reconcile(result, s, roster(db, s['snapshot_id']))
    receipt = db.execute('SELECT request_digest FROM attendance.result_receipts WHERE result_id=%s',
                          (result['result_id'],)).fetchone()
    if receipt:
        if receipt['request_digest'] != digest(result) or s['current_result_id'] != result['result_id']:
            raise ServiceError(409)
        return 200, public_session(s)
    db.execute('INSERT INTO attendance.recognition_results '
               '(result_id,session_id,job_id,schema_version,outcome,detection_count,correlation_id) '
               "VALUES (%s,%s,%s,'1.0.0','completed',%s,%s)",
               (result['result_id'], s['session_id'], result['job_id'], len(result['detections']), trace))
    db.execute('INSERT INTO attendance.result_receipts VALUES (%s,%s)', (result['result_id'], digest(result)))
    for row in rows:
        db.execute('INSERT INTO attendance.proposals VALUES (%s,%s,%s,%s,%s)',
                   (s['session_id'], result['result_id'], s['snapshot_id'], row['student_id'], row['proposed_status']))
    for flag in flags:
        db.execute('INSERT INTO attendance.review_flags VALUES (%s,%s,%s)', (s['session_id'], result['result_id'], flag))
    before = dict(public_session(s), recognition_result_id=s['current_result_id'])
    advance(db, s, result['result_id'])
    s.update(current_result_id=result['result_id'], state='review_required')
    audit(db, s['session_id'], actor, trace, 'reconciled', before,
          dict(public_session(s), recognition_result_id=result['result_id']), 'Recorded completed result')
    return 200, public_session(s)


def save_review(db, s, body, actor, trace, *, complete):
    mutable(s, body)
    result = db.execute('SELECT * FROM attendance.recognition_results WHERE result_id=%s',
                        (s['current_result_id'],)).fetchone()
    if not result or result['outcome'] != 'completed':
        raise ServiceError(409)
    flags = [r['detection_id'] for r in db.execute('SELECT detection_id FROM attendance.review_flags WHERE result_id=%s',
                                                 (s['current_result_id'],)).fetchall()]
    check_review(body, s, roster(db, s['snapshot_id']), flags, result['detection_count'], complete=complete)
    try:
        before = current_review(db, s)
    except ServiceError:
        before = None
    advance(db, s)
    rid, now = uuid4().hex, timestamp(db)
    doc = {k: body[k] for k in ('snapshot_id', 'roster_version', 'recognition_result_id', 'decisions', 'resolutions', 'reason')}
    if 'no_faces_reason' in body:
        doc['no_faces_reason'] = body['no_faces_reason']
    doc.update(review_id=rid, session_id=s['session_id'], reviewer_id=actor, saved_at=now,
               revision=s['revision'], current_revision=s['revision'], state='reviewed' if complete else 'draft')
    if complete:
        db.execute('INSERT INTO attendance.reviews VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)',
                   (rid, s['session_id'], s['current_result_id'], s['snapshot_id'], s['revision'], actor, now,
                    body['reason'], body.get('no_faces_reason'), trace))
        for decision in body['decisions']:
            db.execute('INSERT INTO attendance.review_decisions VALUES (%s,%s,%s,%s,%s)',
                       (rid, s['snapshot_id'], decision['student_id'], decision['status'], decision['reason']))
        for resolution in body['resolutions']:
            db.execute('INSERT INTO attendance.review_resolutions VALUES (%s,%s,%s,%s,%s,%s,%s)',
                       (rid, s['session_id'], s['current_result_id'], s['snapshot_id'], resolution['detection_id'],
                        resolution['student_id'], resolution['reason']))
    else:
        db.execute('INSERT INTO attendance.review_drafts '
                   '(review_id,session_id,result_id,snapshot_id,session_revision,reviewer_id,saved_at,reason,no_faces_reason,correlation_id) '
                   'VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)',
                   (rid, s['session_id'], s['current_result_id'], s['snapshot_id'], s['revision'], actor, now,
                    body['reason'], body.get('no_faces_reason'), trace))
        for position, decision in enumerate(body['decisions'], 1):
            db.execute('INSERT INTO attendance.draft_decisions VALUES (%s,%s,%s,%s,%s,%s,%s,%s)',
                       (rid, s['session_id'], s['current_result_id'], s['snapshot_id'], decision['student_id'], position,
                        decision['status'], decision['reason']))
        for position, resolution in enumerate(body['resolutions'], 1):
            db.execute('INSERT INTO attendance.draft_resolutions VALUES (%s,%s,%s,%s,%s,%s,%s,%s)',
                       (rid, s['session_id'], s['current_result_id'], s['snapshot_id'], resolution['detection_id'], position,
                        resolution['student_id'], resolution['reason']))
    audit(db, s['session_id'], actor, trace, 'review_submitted' if complete else 'draft_saved', before, doc, body['reason'])
    if complete:
        return 201, dict(review_id=rid, session_id=s['session_id'], reviewer_id=actor,
                         reviewed_at=now, revision=s['revision'], state='reviewed')
    return 200, doc


def finalize(db, s, body, actor, trace):
    mutable(s, body)
    if s['state'] != 'reviewed':
        raise ServiceError(409)
    review = current_review(db, s)
    if body['review_id'] != review['review_id'] or review['state'] != 'reviewed':
        raise ServiceError(409)
    # Database assert_review also rechecks current result, complete decisions and flags.
    db.execute('SELECT attendance.assert_review(%s)', (review['review_id'],))
    fid, eid, now = uuid4().hex, uuid4().hex, timestamp(db)
    payload = {k: s[k] for k in ('session_id', 'module_id', 'snapshot_id', 'roster_version')}
    payload.update(finalization_id=fid, review_id=review['review_id'], finalized_by=actor,
                   finalized_at=now, export_version=1, state='finalized')
    db.execute('INSERT INTO attendance.finalizations '
               '(finalization_id,session_id,result_id,review_id,finalized_by,finalized_at,reason,correlation_id) '
               'VALUES (%s,%s,%s,%s,%s,%s,%s,%s)',
               (fid, s['session_id'], s['current_result_id'], review['review_id'], actor, now, body['reason'], trace))
    event = dict(event_id=eid, event_type='attendance.generated', schema_version='1.0.0',
                 correlation_id=trace, occurred_at=now, payload=payload)
    from scripts.kafka.events import encode
    encode('attendance.generated', event)
    db.execute('INSERT INTO attendance.finalization_outbox (event_id,session_id) VALUES (%s,%s)', (eid, s['session_id']))
    audit(db, s['session_id'], actor, trace, 'session_finalized', public_session(s), payload, body['reason'])
    return 201, payload


def finalization_payload(db, sid):
    row = required(db.execute('SELECT f.*,s.snapshot_id,r.module_id,r.roster_version FROM attendance.finalizations f '
                               'JOIN attendance.sessions s USING(session_id) '
                               'JOIN attendance.roster_snapshots r USING(snapshot_id) WHERE f.session_id=%s', (sid,)).fetchone())
    payload = {k: row[k] for k in ('finalization_id', 'session_id', 'module_id', 'snapshot_id', 'roster_version',
                                  'review_id', 'finalized_by', 'export_version')}
    payload.update(state='finalized', finalized_at=row['finalized_at'].astimezone(timezone.utc).isoformat().replace('+00:00', 'Z'))
    return payload, row['correlation_id']


def outbox_event(db, row):
    payload, trace = finalization_payload(db, row['session_id'])
    return dict(event_id=row['event_id'], event_type='attendance.generated', schema_version=row['schema_version'],
                correlation_id=trace, occurred_at=payload['finalized_at'], payload=payload)


def replay(db, operation, receipt):
    value = receipt['result_value']
    if operation == 'finalizeAttendance':
        payload, _trace = finalization_payload(db, receipt['resource'])
    elif operation == 'reviewAttendance':
        row = required(db.execute('SELECT * FROM attendance.reviews WHERE review_id=%s', (value,)).fetchone())
        payload = dict(review_id=value, session_id=row['session_id'], reviewer_id=row['reviewer_id'],
                       reviewed_at=row['reviewed_at'].astimezone(timezone.utc).isoformat().replace('+00:00', 'Z'),
                       revision=row['session_revision'], state='reviewed')
    elif operation == 'saveAttendanceReviewDraft':
        row = required(db.execute('SELECT * FROM attendance.review_drafts WHERE review_id=%s', (value,)).fetchone())
        s = session(db, row['session_id'])
        payload = review_document(db, row, s['roster_version'], draft=True)
    else:
        payload = public_session(session(db, value))
        payload.update(revision=receipt['response_revision'], state=receipt['response_state'])
    return receipt['response_status'], payload


def read(db, operation, s):
    sid = s['session_id']
    if operation == 'getAttendanceSession':
        return 200, public_session(s)
    if operation == 'getAttendanceFinalization':
        if s['state'] != 'finalized':
            raise ServiceError(409)
        payload, _trace = finalization_payload(db, sid)
        return 200, payload
    if operation == 'getCurrentAttendanceReview':
        return 200, current_review(db, s)
    if operation == 'listSessionPhotos':
        rows = db.execute('SELECT photo_id,correlation_id FROM attendance.photo_objects WHERE session_id=%s '
                           'ORDER BY stored_at,photo_id', (sid,)).fetchall()
        return 200, {'items': [dict(r, session_id=sid, snapshot_id=s['snapshot_id'],
                                     roster_version=s['roster_version'], state='stored') for r in rows]}
    if operation == 'getAttendanceReconciliation':
        if s['state'] != 'review_required':
            raise ServiceError(409)
        rows = db.execute('SELECT p.student_id,p.proposed_status FROM attendance.proposals p '
                           'JOIN attendance.roster_rows r USING(snapshot_id,student_id) WHERE result_id=%s '
                           'ORDER BY roster_position', (s['current_result_id'],)).fetchall()
        flags = db.execute('SELECT detection_id FROM attendance.review_flags WHERE result_id=%s ORDER BY detection_id',
                            (s['current_result_id'],)).fetchall()
        return 200, dict(session_id=sid, snapshot_id=s['snapshot_id'], roster_version=s['roster_version'],
                         recognition_result_id=s['current_result_id'], revision=s['revision'], review_required=True,
                         rows=rows, flagged_detection_ids=[r['detection_id'] for r in flags])
    if operation == 'exportAttendance':
        if s['state'] != 'finalized':
            raise ServiceError(409)
        rows = db.execute('SELECT student_id,student_name,status FROM attendance.final_decisions '
                           'WHERE session_id=%s ORDER BY roster_position', (sid,)).fetchall()
        output = io.StringIO(newline='')
        writer = csv.writer(output, lineterminator='\n')
        writer.writerow(('student_id', 'student_name', 'status'))
        quoted = csv.writer(output, lineterminator='\n', quoting=csv.QUOTE_ALL)
        for row in rows:
            cells = tuple(spreadsheet_cell(row[k]) for k in ('student_id', 'student_name', 'status'))
            (quoted if any('\r' in cell for cell in cells) else writer).writerow(cells)
        return 200, output.getvalue()
    raise ServiceError(404)


def spreadsheet_cell(value):
    if value.startswith(('\t', '\r', '\n')) or value.lstrip().startswith(('=', '+', '-', '@', '＝', '＋', '－', '＠')):
        return "'" + value
    return value


def execute(db, operation, params, body, identity, project, key, trace, dependencies):
    op = operation['operationId']
    read_only = op in ('getAttendanceSession', 'getAttendanceReconciliation',
                       'getCurrentAttendanceReview', 'getAttendanceFinalization', 'exportAttendance',
                       'listSessionPhotos')
    if not read_only and key is None:
        raise ServiceError(400)
    sid = params.get('session_id')
    s = session(db, sid, lock=not read_only and op != 'reconcileAttendance') if sid is not None else None
    module = s['module_id'] if s else body['module_id']
    if not allows(identity, operation['x-authorization'], Scope(project, module)) or (s and not owns(identity, s)):
        raise ServiceError(403)
    if read_only:
        response = read(db, op, s)
        if op == 'getAttendanceSession' and not identity.human:
            # Services only (#198): Recognition refuses a teacher who is not the owner.
            response = (response[0], dict(response[1], owner_id=s['created_by']))
        if op == 'exportAttendance':
            audit(db, s['session_id'], identity.subject_id, trace, 'csv_exported', None,
                  {'export_version': 1}, 'Authorized CSV download')
        return response
    scope = (identity.subject_id, op, s['session_id'] if s else module, key)
    result, upstream_error = None, None
    if op == 'reconcileAttendance':
        existing = db.execute('SELECT * FROM attendance.mutation_receipts WHERE '
                              '(subject_id,operation,resource,idempotency_key)=(%s,%s,%s,%s)', scope).fetchone()
        if existing is None:
            mutable(s, body)
            try:
                result = dependencies.result(body['recognition_result_id'], trace)
            except Exception as exc:
                upstream_error = exc
        s = session(db, sid)
        if not allows(identity, operation['x-authorization'], Scope(project, s['module_id'])) or not owns(identity, s):
            raise ServiceError(403)
    db.execute('SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))', (str(scope),))
    receipt = db.execute('SELECT * FROM attendance.mutation_receipts WHERE '
                         '(subject_id,operation,resource,idempotency_key)=(%s,%s,%s,%s)', scope).fetchone()
    if receipt:
        if receipt['request_digest'] != digest(body):
            raise ServiceError(409)
        if op == 'reconcileAttendance' and (not s['current_photo_id']
                or s['current_result_id'] != body['recognition_result_id']):
            raise ServiceError(409)
        return replay(db, op, receipt)
    actor = identity.subject_id
    if op == 'createAttendanceSession':
        response = create(db, body, actor, trace, dependencies)
    elif op == 'reconcileAttendance':
        if upstream_error is not None:
            mutable(s, body)
            raise upstream_error
        response = reconciliation(db, s, body, actor, trace, result)
    elif op in ('reviewAttendance', 'saveAttendanceReviewDraft'):
        response = save_review(db, s, body, actor, trace, complete=op == 'reviewAttendance')
    elif op == 'finalizeAttendance':
        response = finalize(db, s, body, actor, trace)
    else:
        # Swift upload coordination belongs to S02-09/S03-05 integration.
        raise ServiceError(503)
    status, payload = response
    value = payload.get('finalization_id') or payload.get('review_id') or payload['session_id']
    db.execute('INSERT INTO attendance.mutation_receipts VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)',
               (*scope, digest(body), value, payload.get('revision', s['revision'] if s else 1), payload['state'], status))
    return response
