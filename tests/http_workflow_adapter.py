"""Synthetic S01-08 scenario model, not HTTP servers or Keystone integration.

Trusted tests supply snapshots/permissions/events. Reuse the unchanged S01-02
adapter for final decisions and CSV, rather than creating new business rules.
"""
from copy import deepcopy

from attendance_adapter import AttendanceAdapter, AcceptanceError, SyntheticExportAuthorizer


class HttpFailure(ValueError):
    def __init__(self, status):
        self.status = status
        super().__init__(f'Synthetic HTTP {status}')


class Workflow:
    def __init__(self, checks):
        self.checks = checks
        self.examples = checks.load(checks.FIXTURES / 'http/valid.json')
        self.roster = deepcopy(next(e['body'] for e in self.examples if e['path'] == '/modules/{module_id}/rosters/current' and e['status'] == '200'))
        self.grants = {}
        self.admin_project = 'synthetic-students-project'
        self.records = {'/students': {}, '/modules': {}}
        self.recorded_flags = {}
        self.export_authority = SyntheticExportAuthorizer()
        self.official = True
        self.revision = 1
        self.session = None
        self.photo = None
        self.job = None
        self.result = None
        self.saved = None
        self.receipts = {}
        self.events = {}
        self.completions = {}

    def credential(self, module='synthetic-module', permissions=None, *,
                   role='teacher', human=True, project=None, project_permissions=(),
                   subject='synthetic-reviewer'):
        # Only trusted test setup calls this method. Opaque contexts never come
        # from request bodies or role/module claims made by a simulated client.
        permissions = set(permissions if permissions is not None else (
            'students.roster.read', 'attendance.create', 'attendance.upload',
            'attendance.read', 'recognition.read', 'attendance.review',
            'attendance.finalize', 'attendance.export'))
        handle = self.export_authority.issue(subject, {module: permissions})
        self.grants[handle] = {
            'modules': {module: permissions}, 'role': role, 'human': human,
            'project': project, 'project_permissions': set(project_permissions), 'subject': subject,
        }
        return handle

    def authorize(self, credential, rule, module=None):
        if type(credential) is not object or credential not in self.grants:
            raise HttpFailure(401)
        grant = self.grants[credential]
        if grant['role'] not in rule['allowed_roles'] or (rule.get('human_only') and not grant['human']):
            raise HttpFailure(403)
        if rule.get('project_scope_required'):
            if grant['project'] != self.admin_project:
                raise HttpFailure(403)
            permissions = grant['project_permissions']
        else:
            permissions = grant['modules'].get(module or self.roster['module_id'], ())
        if rule['required_permission'] not in permissions:
            raise HttpFailure(403)
        return grant['subject']

    def require(self, credential, permission, module=None):
        return self.authorize(credential, {
            'allowed_roles': ('teacher', 'admin', 'worker'), 'required_permission': permission,
        }, module)

    def create_catalog_record(self, credential, path, body):
        operation = self.checks.http_spec('students')['paths'][path]['post']
        self.authorize(credential, operation['x-authorization'])
        self.checks.validator(operation['requestBody']['content']['application/json']['schema']).validate(body)
        identifier = body['student_id' if path == '/students' else 'module_id']
        records = self.records[path]
        if identifier in records:
            raise HttpFailure(409)
        records[identifier] = deepcopy(body)
        return deepcopy(records[identifier])

    def revoke(self, credential):
        self.grants.pop(credential, None)
        self.export_authority.revoke(credential)

    def revoke_export_permission(self, credential):
        self.grants[credential]['modules'][self.roster['module_id']].discard('attendance.export')

    def discover(self, credential, module='synthetic-module'):
        self.require(credential, 'students.roster.read', module)
        if not self.official:
            raise HttpFailure(404)
        return deepcopy(self.roster)

    def create(self, credential, selection):
        self.require(credential, 'attendance.create', selection['module_id'])
        if not self.official or any(selection[k] != self.roster[k] for k in ('module_id', 'snapshot_id', 'roster_version')):
            raise HttpFailure(409)
        roster = dict(deepcopy(self.roster), version=self.roster['roster_version'])
        self.session = AttendanceAdapter(roster, export_authorizer=self.export_authority)

    def upload(self, credential, key, placeholder='SYNTHETIC-MULTIPART-PLACEHOLDER'):
        self.require(credential, 'attendance.upload')
        if key in self.receipts:
            if self.receipts[key][0] != placeholder:
                raise HttpFailure(409)
            return deepcopy(self.receipts[key][1])
        receipt = next(e['body'] for e in self.examples if e['id'] == 'http-114')
        self.photo = dict(receipt, snapshot_id=self.session.roster['snapshot_id'],
                          roster_version=self.session.roster['version'])
        self.receipts[key] = (placeholder, deepcopy(receipt))
        return deepcopy(receipt)

    def photos(self, credential):
        self.require(credential, 'attendance.read')
        return {'items': [deepcopy(self.photo)] if self.photo else []}

    def deliver_photo(self, event):
        self.checks.validate_consumer_event('photo.stored', event)
        event_id = event['event_id']
        if event_id in self.events:
            if self.events[event_id] != event:
                raise HttpFailure(409)
            return
        bindings = ('photo_id', 'session_id', 'snapshot_id', 'roster_version')
        if (not self.photo or any(event['payload'][k] != self.photo[k] for k in bindings)
                or event['payload']['module_id'] != self.roster['module_id']
                or event['correlation_id'] != self.photo['correlation_id']):
            raise HttpFailure(409)
        if self.job is None:
            job = next(e['body'] for e in self.examples if e['id'] == 'http-77')
            if any(job[k] != self.photo[k] for k in (*bindings, 'correlation_id')):
                raise HttpFailure(409)
            self.job = deepcopy(job)
        self.events[event_id] = deepcopy(event)

    def jobs(self, credential, session_id='synthetic-session', photo_id='synthetic-photo'):
        self.require(credential, 'recognition.read')
        if not self.photo or (session_id, photo_id) != (self.photo['session_id'], self.photo['photo_id']):
            raise HttpFailure(404)
        return {'items': [deepcopy(self.job)] if self.job else []}

    def poll(self, credential):
        self.require(credential, 'recognition.read')
        return deepcopy(self.job)

    def receive(self, event, result, job):
        self.checks.validate_recognition_completion(event, result, job, consumer=True)
        if any(job[k] != self.job[k] for k in ('photo_id', 'job_id', 'session_id', 'snapshot_id', 'roster_version', 'correlation_id')):
            raise HttpFailure(409)
        if self.job['result_id'] is not None and job != self.job:
            raise HttpFailure(409)
        receipt = (deepcopy(event), deepcopy(result))
        if event['event_id'] in self.completions:
            if self.completions[event['event_id']] != receipt:
                raise HttpFailure(409)
            return
        if result == self.result:
            self.completions[event['event_id']] = receipt
            return
        # Translate transport names into the unchanged S01-02 test vocabulary.
        local = {k: deepcopy(result[k]) for k in ('session_id', 'snapshot_id', 'roster_version', 'outcome', 'detections')}
        local['event_id'] = result['result_id']
        self.session.receive(local)
        self.completions[event['event_id']] = receipt
        self.recorded_flags[result['session_id'], result['result_id']] = set(self.session.draft()['flags'])
        self.job, self.result = deepcopy(job), deepcopy(result)
        self.revision += 1

    def review(self, credential):
        self.require(credential, 'attendance.review')
        if self.saved is None:
            raise HttpFailure(404)
        saved = deepcopy(self.saved)
        saved['current_revision'] = self.revision
        if saved['revision'] != self.revision:
            saved['state'] = 'stale'
        elif self.session.final_rows is not None:
            saved['state'] = 'finalized'
        return saved

    def save(self, credential, request, *, complete=False):
        path, method = ('reviews', 'post') if complete else ('review-draft', 'put')
        operation = self.checks.http_spec('attendance')['paths'][f'/sessions/{{session_id}}/{path}'][method]
        subject = self.authorize(credential, operation['x-authorization'])
        if request['expected_revision'] != self.revision:
            raise HttpFailure(412)
        if self.session.final_rows is not None or not self.result or self.result['outcome'] != 'completed':
            raise HttpFailure(409)
        if any(request[k] != self.result[k] for k in ('snapshot_id', 'roster_version')) or request['recognition_result_id'] != self.result['result_id']:
            raise HttpFailure(409)
        self.checks.unique_ids(request['decisions'], 'student_id')
        self.checks.unique_ids(request['resolutions'], 'detection_id')
        ids = set(self.session.ids)
        flag_ids = self.recorded_flags[self.result['session_id'], self.result['result_id']]
        if any(d['student_id'] not in ids for d in request['decisions']):
            raise HttpFailure(409)
        if any(r['detection_id'] not in flag_ids or r['student_id'] is not None and r['student_id'] not in ids for r in request['resolutions']):
            raise HttpFailure(409)
        if complete:
            # Use a disposable copy: completeness checking must not finalize the
            # real scenario or generate partial audit on failed submissions.
            probe = deepcopy(self.session)
            probe.finalize(self.local_review(dict(request, reviewer_id=subject)), authorized=True)
        self.revision += 1
        self.saved = {k: deepcopy(request[k]) for k in ('snapshot_id', 'roster_version', 'recognition_result_id', 'decisions', 'resolutions', 'reason')}
        if 'no_faces_reason' in request:
            self.saved['no_faces_reason'] = request['no_faces_reason']
        self.saved.update(review_id=f'synthetic-review-{self.revision}', session_id='synthetic-session',
                          revision=self.revision, current_revision=self.revision, state='reviewed' if complete else 'draft',
                          reviewer_id=subject, saved_at='2026-01-01T10:00:00Z')
        return deepcopy(self.saved)

    def local_review(self, value):
        result = {k: deepcopy(value[k]) for k in ('snapshot_id', 'roster_version', 'decisions', 'resolutions', 'reason')}
        result.update(session_id='synthetic-session', recognition_event_id=value['recognition_result_id'],
                      reviewer_id=value['reviewer_id'], reviewed_at='2026-01-01T10:00:00Z')
        if 'no_faces_reason' in value:
            result['no_faces_reason'] = value['no_faces_reason']
        return result

    def finalize(self, credential, review_id, expected_revision, *, reason):
        operation = self.checks.http_spec('attendance')['paths']['/sessions/{session_id}/finalizations']['post']
        subject = self.authorize(credential, operation['x-authorization'])
        schema = operation['requestBody']['content']['application/json']['schema']
        self.checks.validator(schema).validate(dict(review_id=review_id, expected_revision=expected_revision, reason=reason))
        if expected_revision != self.revision:
            raise HttpFailure(412)
        if not self.saved or self.saved['state'] != 'reviewed' or self.saved['review_id'] != review_id or self.saved['revision'] != self.revision:
            raise HttpFailure(409)
        self.session.finalize(self.local_review(self.saved), authorized=True)
        self.session.audit[-1].update(who=subject, why=reason)

    def export(self, credential):
        # Check current authorization before state, even on repeated downloads.
        self.require(credential, 'attendance.export')
        try:
            return self.session.export_csv(credential=credential)
        except AcceptanceError as error:
            raise HttpFailure(409) from error
