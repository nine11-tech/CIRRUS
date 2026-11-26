"""Offline R1 regression scenarios; no service/IAM/deployment evidence."""
from copy import deepcopy
import unittest

from jsonschema import ValidationError

from test_contracts import checks
from attendance_adapter import AcceptanceError
from http_workflow_adapter import Workflow, HttpFailure


class HttpWorkflowTests(unittest.TestCase):
    def setUp(self):
        self.flow = Workflow(checks)
        self.actor = self.flow.credential()
        self.http = self.flow.examples
        self.result = deepcopy(next(e['body'] for e in self.http if e['path'] == '/results/{result_id}' and e['status'] == '200'))
        self.review = deepcopy(next(e['body'] for e in self.http if e['path'].endswith('/reviews') and e['direction'] == 'request'))
        self.event = checks.load(checks.FIXTURES / 'kafka/valid/recognition.completed.json')
        self.finalization_reason = next(e['body']['reason'] for e in self.http if e['id'] == 'http-144')
        self.job = deepcopy(next(e['body'] for e in self.http if e['id'] == 'job-completed'))
        self.photo_event = checks.load(checks.FIXTURES / 'kafka/valid/photo.stored.json')

    def example(self, fixture_id):
        return next(e for e in self.http if e['id'] == fixture_id)

    def failure(self, status, callback, *args, **kwargs):
        with self.assertRaises(HttpFailure) as error:
            callback(*args, **kwargs)
        self.assertEqual(error.exception.status, status)

    def wire(self, service, path, body, *, method='get', direction='response', status='200'):
        e = deepcopy(next(e for e in self.http if (e['service'], e['path'], e['method'], e['direction'], e.get('status', status)) == (service, path, method, direction, status)))
        e['body'] = deepcopy(body)
        checks.validate_http(e)

    def begin_upload(self):
        roster = self.flow.discover(self.actor)
        self.wire('students', '/modules/{module_id}/rosters/current', roster)
        selection = {k: roster[k] for k in ('module_id', 'snapshot_id', 'roster_version')}
        self.wire('attendance', '/sessions', selection, method='post', direction='request', status='201')
        self.flow.create(self.actor, selection)
        session = self.example('http-99')
        checks.validate_http(session)
        self.assertEqual({k: session['body'][k] for k in selection}, selection)
        self.assertEqual(session['body']['session_id'], self.flow.session.session_id)

        request, response = self.example('http-113'), self.example('http-114')
        checks.validate_http(request)
        checks.validate_http(response)
        parameters = request['request_parameters']
        self.assertEqual(response['request_parameters'], parameters)
        receipt = self.flow.upload(self.actor, parameters['Idempotency-Key'], request['body']['file'])
        self.assertEqual(receipt['session_id'], session['body']['session_id'])
        self.assertEqual(parameters['session_id'], receipt['session_id'])
        self.assertEqual(receipt['correlation_id'], parameters['X-Correlation-ID'],
                         'Original upload trace mismatch between POST request and 201 receipt')

        listing = self.example('r1-attendance-listSessionPhotos-200-response')
        checks.validate_http(listing)
        listed, = listing['body']['items']
        self.assertEqual(receipt['photo_id'], listed['photo_id'],
                         'Upload photo binding mismatch between POST 201 and GET photo list')
        self.assertEqual(receipt['session_id'], listing['request_parameters']['session_id'])
        stored = dict(receipt, snapshot_id=selection['snapshot_id'], roster_version=selection['roster_version'])
        self.assertEqual(listed, stored)
        self.assertEqual(self.flow.photos(self.actor), listing['body'])
        return receipt

    def start(self):
        receipt = self.begin_upload()
        self.assertEqual(self.photo_event['correlation_id'], receipt['correlation_id'])
        job_request = self.example('http-76')
        checks.validate_http(job_request)
        self.assertEqual(job_request['request_parameters']['X-Correlation-ID'], receipt['correlation_id'])
        self.assertEqual(job_request['body'], self.photo_event['payload'])
        checks.validate_http(self.example('http-77'))
        self.flow.deliver_photo(self.photo_event)
        discovery = self.example('job-discovered')
        checks.validate_http(discovery)
        self.assertEqual(discovery['request_parameters']['session_id'], receipt['session_id'])
        self.assertEqual(discovery['request_parameters']['photo_id'], receipt['photo_id'])
        self.assertEqual(self.flow.jobs(self.actor, receipt['session_id'], receipt['photo_id']), discovery['body'])
        queued = self.example('http-84')
        checks.validate_http(queued)
        self.assertEqual(queued['request_parameters']['job_id'], self.flow.poll(self.actor)['job_id'])
        self.assertEqual(queued['body'], self.flow.poll(self.actor))
        return receipt

    def completed(self):
        self.start()
        self.flow.receive(self.event, self.result, self.job)
        self.review['expected_revision'] = self.flow.revision

    def review_from_reconciliation(self):
        publication = self.example('http-129')
        published = publication['body']
        session_id, result_id = self.result['session_id'], self.result['result_id']
        self.assertEqual(publication['request_parameters']['session_id'], session_id)
        self.assertEqual(published['session_id'], session_id)
        self.assertEqual(published['recognition_result_id'], result_id)
        for field in ('snapshot_id', 'roster_version'):
            self.assertEqual(published[field], self.result[field])
        self.assertEqual(published['revision'], self.flow.revision)
        flags = published['flagged_detection_ids']
        recorded = self.flow.recorded_flags[session_id, result_id]
        self.assertEqual(set(flags), recorded, 'Published flag list does not match recorded flags')
        self.assertEqual(len(flags), len(recorded), 'Duplicate published flag identifiers')
        checks.validate_http(publication)

        # Human choices come from the review fixture. The published rows and
        # flags determine which choices the client actually submits.
        decisions = {d['student_id']: d for d in self.review['decisions']}
        resolutions = {r['detection_id']: r for r in self.review['resolutions']}
        return {
            'expected_revision': published['revision'],
            'snapshot_id': published['snapshot_id'],
            'roster_version': published['roster_version'],
            'recognition_result_id': published['recognition_result_id'],
            'decisions': [deepcopy(decisions[row['student_id']]) for row in published['rows']],
            'resolutions': [deepcopy(resolutions[flag]) for flag in flags],
            'reason': self.review['reason'],
        }

    def test_catalog_creation_requires_trusted_administrative_project(self):
        grant = dict(role='admin', project=self.flow.admin_project,
                     project_permissions=('students.manage',))
        allowed = self.flow.credential(**grant)
        denied = [
            self.flow.credential(**dict(grant, project='different-project')),
            self.flow.credential(**dict(grant, project=None), permissions=('students.manage',)),
            self.flow.credential(**dict(grant, project_permissions=())),
            self.flow.credential(**dict(grant, role='teacher')),
            self.flow.credential(**dict(grant, human=False)),
        ]
        for path in ('/students', '/modules'):
            body = next(e['body'] for e in self.http if e['path'] == path and e['direction'] == 'request')
            with self.subTest(path=path):
                rule = checks.http_spec('students')['paths'][path]['post']['x-authorization']
                self.assertFalse(rule['module_scope_required'])
                self.assertTrue(rule['project_scope_required'])
                for credential in denied:
                    self.failure(403, self.flow.create_catalog_record, credential, path, body)
                forged = dict(role='admin', project=self.flow.admin_project)
                self.failure(401, self.flow.create_catalog_record, forged, path, body)
                with self.assertRaises(ValidationError):
                    self.flow.create_catalog_record(allowed, path, dict(body, project_id=self.flow.admin_project))
                self.assertEqual(self.flow.records[path], {})
                self.assertEqual(self.flow.create_catalog_record(allowed, path, body), body)
                self.failure(403, self.flow.create_catalog_record, denied[0], path, body)
                self.failure(409, self.flow.create_catalog_record, allowed, path, body)

    def test_review_writes_require_human_role_and_current_module_permission(self):
        self.completed()
        denied = [
            self.flow.credential(role='worker'),
            self.flow.credential(role='admin', human=False),
            self.flow.credential(permissions=('attendance.read',)),
            self.flow.credential('synthetic-other-module', role='admin'),
        ]
        for complete in (False, True):
            with self.subTest(complete=complete):
                for credential in denied:
                    self.failure(403, self.flow.save, credential, self.review, complete=complete)
                self.failure(401, self.flow.save, None, self.review, complete=complete)
                self.assertIsNone(self.flow.saved)
                self.assertEqual(self.review['expected_revision'], self.flow.revision)
        draft = self.flow.save(self.actor, self.review)
        admin = self.flow.credential(role='admin', subject='synthetic-human-admin')
        self.review['expected_revision'] = draft['revision']
        reviewed = self.flow.save(admin, self.review, complete=True)
        self.assertEqual(reviewed['reviewer_id'], 'synthetic-human-admin')

    def test_only_recorded_current_result_flags_resolve_and_manual_decisions_survive(self):
        self.start()
        self.result['detections'].append({
            'detection_id': 'face-unflagged', 'assessment': 'reliable', 'candidates': ['SYN-003'],
        })
        self.flow.receive(self.event, self.result, self.job)
        self.review = self.review_from_reconciliation()
        self.flow.recorded_flags[self.result['session_id'], 'other-result'] = {'face-previous'}
        for detection_id in ('face-unflagged', 'face-previous', 'face-missing'):
            changed = deepcopy(self.review)
            changed['resolutions'].append(dict(detection_id=detection_id, student_id='SYN-003', reason='Synthetic correction'))
            for complete in (False, True):
                with self.subTest(detection_id=detection_id, complete=complete):
                    self.failure(409, self.flow.save, self.actor, changed, complete=complete)
                    self.assertIsNone(self.flow.saved)
        missing = dict(self.review, resolutions=self.review['resolutions'][:-1])
        with self.assertRaisesRegex(AcceptanceError, 'Unresolved recognition flags'):
            self.flow.save(self.actor, missing, complete=True)
        draft = self.flow.save(self.actor, missing)
        self.failure(409, self.flow.finalize, self.actor, draft['review_id'], draft['revision'],
                     reason=self.finalization_reason)
        self.review['expected_revision'] = draft['revision']
        decision = next(d for d in self.review['decisions'] if d['student_id'] == 'SYN-003')
        decision.update(status='A', reason='Synthetic manual absence overrides proposal')
        saved = self.flow.save(self.actor, self.review, complete=True)
        self.flow.finalize(self.actor, saved['review_id'], saved['revision'], reason=self.finalization_reason)
        self.assertEqual(self.flow.session.final_rows[0]['status'], 'A')
        self.assertEqual(next(a for a in self.flow.session.audit if a['subject'] == 'SYN-003')['why'], decision['reason'])

    def test_finalization_uses_distinct_reason_and_authorized_actor(self):
        self.completed()
        saved = self.flow.save(self.actor, self.review, complete=True)
        args = (saved['review_id'], saved['revision'])
        self.failure(403, self.flow.finalize, self.flow.credential(role='worker'), *args, reason=self.finalization_reason)
        self.failure(403, self.flow.finalize, self.flow.credential(permissions=('attendance.review',)), *args, reason=self.finalization_reason)
        finalizer = self.flow.credential(role='admin', subject='synthetic-finalizer')
        for reason in (None, '', '   ', 'a' * 201):
            with self.subTest(reason=reason), self.assertRaises(ValidationError):
                self.flow.finalize(finalizer, *args, reason=reason)
        self.assertIsNone(self.flow.session.final_rows)
        self.assertEqual(self.flow.session.audit, [])
        self.assertNotEqual(saved['reason'], self.finalization_reason)
        self.flow.finalize(finalizer, *args, reason=self.finalization_reason)
        self.assertEqual(self.flow.saved['reason'], saved['reason'])
        self.assertEqual(self.flow.session.audit[-1]['why'], self.finalization_reason)
        self.assertEqual(self.flow.session.audit[-1]['who'], 'synthetic-finalizer')
        self.assertEqual(self.flow.session.audit[0]['who'], saved['reviewer_id'])

    def test_photo_event_mismatches_rejected_before_job_or_receipt(self):
        self.begin_upload()
        for field in ('photo_id', 'session_id', 'module_id', 'snapshot_id', 'roster_version', 'correlation_id'):
            event = deepcopy(self.photo_event)
            fields = event if field == 'correlation_id' else event['payload']
            fields[field] = 2 if field == 'roster_version' else 'synthetic-other'
            with self.subTest(field=field):
                self.failure(409, self.flow.deliver_photo, event)
                self.assertIsNone(self.flow.job)
                self.assertEqual(self.flow.events, {})
        self.flow.deliver_photo(self.photo_event)
        self.assertEqual(self.flow.job['photo_id'], self.flow.photo['photo_id'])

    def test_completion_checks_terminal_job_independently_of_result_and_event(self):
        self.start()
        for field in ('result_id', 'photo_id', 'status', 'correlation_id'):
            job = dict(self.job, **{field: 'incomplete' if field == 'status' else 'synthetic-other'})
            with self.subTest(field=field), self.assertRaisesRegex(ValueError, 'mismatch'):
                self.flow.receive(self.event, self.result, job)
        # Mutually consistent completion artifacts still cannot change the registered photo.
        job = dict(self.job, photo_id='synthetic-other')
        result = dict(self.result, photo_id='synthetic-other')
        self.failure(409, self.flow.receive, self.event, result, job)
        self.assertIsNone(self.flow.result)
        self.assertEqual(self.flow.completions, {})
        self.flow.receive(self.event, self.result, self.job)

    def test_authorized_discovery_binds_exact_official_snapshot(self):
        self.start()
        self.assertEqual(self.flow.session.roster['snapshot_id'], self.flow.roster['snapshot_id'])
        self.assertEqual(self.flow.session.roster['version'], self.flow.roster['roster_version'])
        # A later official version does not rewrite the bound immutable copy.
        self.flow.roster['roster_version'] = 2
        self.assertEqual(self.flow.session.roster['version'], 1)
        self.failure(409, self.flow.create, self.actor, {'module_id': 'synthetic-module', 'snapshot_id': 'synthetic-roster', 'roster_version': 1})

    def test_discovery_denies_other_modules_and_missing_official_snapshot(self):
        other = self.flow.credential('synthetic-other-module')
        self.failure(403, self.flow.discover, other)
        self.flow.official = False
        self.failure(404, self.flow.discover, self.actor)
        self.failure(403, self.flow.discover, other)  # Auth precedes existence.
        self.failure(401, self.flow.discover, None)
        self.failure(401, self.flow.discover, {'role': 'admin', 'module_id': 'synthetic-module'})

    def test_upload_async_discovery_refresh_and_stable_retries(self):
        first = self.begin_upload()
        request = self.example('http-113')
        key = request['request_parameters']['Idempotency-Key']
        self.assertIsNone(self.flow.job)
        self.wire('attendance', '/sessions/{session_id}/photos', self.flow.photos(self.actor))
        self.wire('recognition', '/jobs', self.flow.jobs(self.actor))
        self.assertEqual(self.flow.jobs(self.actor)['items'], [])
        self.assertEqual(first, self.flow.upload(self.actor, key, request['body']['file']))
        self.failure(409, self.flow.upload, self.actor, key, 'DIFFERENT-SYNTHETIC-CONTENT')
        self.flow.deliver_photo(self.photo_event)
        job_id = self.flow.poll(self.actor)['job_id']
        self.flow.deliver_photo(deepcopy(self.photo_event))
        duplicate = deepcopy(self.photo_event)
        duplicate['event_id'] = 'synthetic-second-delivery'
        self.flow.deliver_photo(duplicate)
        self.assertEqual(self.flow.poll(self.actor)['job_id'], job_id)
        self.assertIsNone(self.flow.poll(self.actor)['result_id'])
        self.wire('recognition', '/jobs', self.flow.jobs(self.actor))
        self.wire('recognition', '/jobs/{job_id}', self.flow.poll(self.actor))
        changed = deepcopy(self.photo_event)
        changed['payload']['photo_id'] = 'synthetic-other-photo'
        self.failure(409, self.flow.deliver_photo, changed)
        self.failure(404, self.flow.jobs, self.actor, photo_id='synthetic-other-photo')
        self.failure(403, self.flow.jobs, self.flow.credential('synthetic-other-module'))
        # Recovery uses stored session/photo IDs, not browser-only job state.
        photo = self.flow.photos(self.actor)['items'][0]
        self.assertEqual(self.flow.jobs(self.actor, photo['session_id'], photo['photo_id'])['items'][0]['job_id'], job_id)

    def test_completed_result_binds_photo_job_result_and_upload_correlation(self):
        receipt = self.start()
        terminal = self.example('job-completed')
        result = self.example('http-91')
        checks.validate_http(terminal)
        checks.validate_http(result)
        self.assertEqual(terminal['request_parameters']['job_id'], self.flow.poll(self.actor)['job_id'])
        self.assertEqual(result['request_parameters']['result_id'], terminal['body']['result_id'])
        self.flow.receive(self.event, self.result, self.job)
        for body in (self.flow.poll(self.actor), self.flow.result):
            self.assertEqual(body['photo_id'], receipt['photo_id'])
            self.assertEqual(body['correlation_id'], receipt['correlation_id'])

    def test_downstream_reads_can_have_independent_http_correlation_ids(self):
        reads = ('r1-attendance-listSessionPhotos-200-response', 'job-discovered',
                 'http-84', 'job-completed', 'http-91')
        for index, fixture_id in enumerate(reads):
            read = self.example(fixture_id)
            request_id = f'synthetic-read-{index}'
            read['request_parameters']['X-Correlation-ID'] = request_id
            read['response_headers']['X-Correlation-ID'] = request_id
        self.test_completed_result_binds_photo_job_result_and_upload_correlation()

    def test_published_reconciliation_drives_complete_review(self):
        self.completed()
        review = self.review_from_reconciliation()
        self.wire('attendance', '/sessions/{session_id}/reviews', review,
                  method='post', direction='request', status='201')
        saved = self.flow.save(self.actor, review, complete=True)
        self.assertEqual(saved['state'], 'reviewed')
        self.assertEqual(saved['resolutions'], review['resolutions'])
        self.flow.finalize(self.actor, saved['review_id'], saved['revision'], reason=self.finalization_reason)
        expected = (checks.ROOT / 'tests/fixtures/attendance/expected-reviewed.csv').read_text()
        self.assertEqual(self.flow.export(self.actor), expected)

    def test_upload_receipt_rejects_individually_mutated_photo_and_trace(self):
        for field, value, reason in (
            ('photo_id', 'synthetic-wrong-upload-photo', 'Upload photo binding mismatch'),
            ('correlation_id', 'synthetic-wrong-upload-trace', 'Original upload trace mismatch'),
        ):
            with self.subTest(field=field):
                self.setUp()
                self.example('http-114')['body'][field] = value
                with self.assertRaisesRegex(AssertionError, reason):
                    self.begin_upload()

    def test_reconciliation_rejects_missing_unexpected_wrong_result_and_duplicate_flags(self):
        self.completed()
        self.flow.recorded_flags[self.result['session_id'], 'other-result'] = {'face-previous'}
        self.flow.recorded_flags['other-session', 'other-result'] = {'face-other-session'}
        published = self.example('http-129')['body']
        original = published['flagged_detection_ids']
        for flags, reason in (
            ([flag for flag in original if flag != 'face-unknown'], 'Published flag list does not match recorded flags'),
            (original + ['face-unexpected'], 'Published flag list does not match recorded flags'),
            (original + ['face-previous'], 'Published flag list does not match recorded flags'),
            (original + ['face-other-session'], 'Published flag list does not match recorded flags'),
            (original + ['face-unknown'], 'Duplicate published flag identifiers'),
        ):
            with self.subTest(flags=flags):
                published['flagged_detection_ids'] = flags
                with self.assertRaisesRegex(AssertionError, reason):
                    self.review_from_reconciliation()

    def test_failed_and_incomplete_are_valid_terminal_results_but_block_review(self):
        for outcome in ('failed', 'incomplete'):
            with self.subTest(outcome=outcome):
                self.setUp()
                self.start()
                result = deepcopy(next(e['body'] for e in self.http if e['id'] == 'result-' + outcome))
                event = deepcopy(self.event)
                event['payload']['outcome'] = outcome
                self.flow.receive(event, result, next(e['body'] for e in self.http if e['id'] == 'job-' + outcome))
                self.wire('recognition', '/jobs/{job_id}', self.flow.poll(self.actor))
                self.wire('recognition', '/results/{result_id}', result)
                self.review['expected_revision'] = self.flow.revision
                self.failure(409, self.flow.save, self.actor, self.review)
                self.assertIsNone(self.flow.session.final_rows)

    def test_saved_partial_review_survives_refresh_without_becoming_finalizable(self):
        self.completed()
        partial = dict(deepcopy(self.review), decisions=self.review['decisions'][:1], resolutions=[])
        self.wire('attendance', '/sessions/{session_id}/review-draft', partial, method='put', direction='request')
        saved = self.flow.save(self.actor, partial)
        self.wire('attendance', '/sessions/{session_id}/review', self.flow.review(self.actor))
        self.assertEqual(saved['review_id'], self.flow.review(self.actor)['review_id'])
        self.assertEqual(saved['decisions'], self.flow.review(self.actor)['decisions'])
        self.failure(409, self.flow.finalize, self.actor, saved['review_id'], self.flow.revision, reason=self.finalization_reason)
        self.failure(412, self.flow.save, self.actor, partial)
        self.review['expected_revision'] = self.flow.review(self.actor)['current_revision']
        reviewed = self.flow.save(self.actor, self.review, complete=True)
        self.assertEqual(self.flow.review(self.actor)['state'], 'reviewed')
        self.flow.finalize(self.actor, reviewed['review_id'], reviewed['revision'], reason=self.finalization_reason)
        self.assertEqual(self.flow.review(self.actor)['state'], 'finalized')
        csv = self.flow.export(self.actor)
        expected = (checks.ROOT / 'tests/fixtures/attendance/expected-reviewed.csv').read_text()
        self.assertEqual(csv, expected)

    def test_missing_review_and_module_scope_denials(self):
        self.completed()
        self.failure(404, self.flow.review, self.actor)
        other = self.flow.credential('synthetic-other-module')
        self.failure(403, self.flow.review, other)
        self.failure(403, self.flow.save, other, self.review)
        self.failure(401, self.flow.review, None)

    def test_completion_replays_preserve_review_revision_and_conflicting_event_is_rejected(self):
        self.completed()
        saved = self.flow.save(self.actor, self.review, complete=True)
        revision = self.flow.revision
        self.flow.receive(deepcopy(self.event), deepcopy(self.result), self.job)
        second = deepcopy(self.event)
        second['event_id'] = 'synthetic-second-completion-delivery'
        self.flow.receive(second, deepcopy(self.result), self.job)
        self.assertEqual(self.flow.revision, revision)
        self.assertEqual(self.flow.review(self.actor)['review_id'], saved['review_id'])
        changed_event = deepcopy(self.event)
        changed_event['payload']['outcome'] = 'incomplete'
        changed_result = dict(deepcopy(self.result), outcome='incomplete')
        self.failure(409, self.flow.receive, changed_event, changed_result, dict(self.job, status='incomplete'))
        self.assertEqual(self.flow.revision, revision)
        self.assertEqual(self.flow.session.audit, [])

    def test_new_valid_result_invalidates_review_and_stale_revision_cannot_finalize(self):
        self.completed()
        saved = self.flow.save(self.actor, self.review, complete=True)
        newer = deepcopy(self.result)
        newer['result_id'] = 'synthetic-new-result'
        # Independent second photo/job supplied by trusted test setup. This is
        # not a transport retry, inference restart or multi-photo merge policy.
        newer.update(job_id='synthetic-next-job', photo_id='synthetic-next-photo')
        self.flow.job = dict(self.flow.job, job_id=newer['job_id'], photo_id=newer['photo_id'], result_id=None, status='queued')
        event = deepcopy(self.event)
        event['event_id'] = 'synthetic-new-completion'
        event['payload']['result_id'] = newer['result_id']
        event['payload']['job_id'] = newer['job_id']
        job = dict(self.job, job_id=newer['job_id'], photo_id=newer['photo_id'], result_id=newer['result_id'])
        self.flow.receive(event, newer, job)
        self.assertEqual(self.flow.review(self.actor)['state'], 'stale')
        self.failure(412, self.flow.finalize, self.actor, saved['review_id'], saved['revision'], reason=self.finalization_reason)
        self.failure(409, self.flow.finalize, self.actor, saved['review_id'], self.flow.revision, reason=self.finalization_reason)

    def test_csv_rechecks_module_permission_and_credential_revocation_every_time(self):
        self.completed()
        self.failure(409, self.flow.export, self.actor)
        saved = self.flow.save(self.actor, self.review, complete=True)
        self.flow.finalize(self.actor, saved['review_id'], saved['revision'], reason=self.finalization_reason)
        self.assertIn(',A\n', self.flow.export(self.actor))
        other = self.flow.credential('synthetic-other-module')
        self.failure(403, self.flow.export, other)
        self.flow.revoke_export_permission(self.actor)
        self.failure(403, self.flow.export, self.actor)
        fresh = self.flow.credential()
        self.flow.revoke(fresh)
        self.failure(401, self.flow.export, fresh)
        self.failure(401, self.flow.export, {'role': 'admin', 'module_id': 'synthetic-module'})
        op = checks.http_spec('attendance')['paths']['/sessions/{session_id}/export']['get']
        self.assertEqual(op['x-authorization']['required_permission'], 'attendance.export')
        self.assertEqual(op['responses']['200']['headers']['Cache-Control']['schema'], {'const': 'no-store'})

    def test_no_faces_requires_manual_reason_and_every_individual_decision(self):
        self.start()
        self.result['detections'] = []
        self.flow.receive(self.event, self.result, self.job)
        self.review.update(expected_revision=self.flow.revision, resolutions=[])
        with self.assertRaises(AcceptanceError):
            self.flow.save(self.actor, self.review, complete=True)
        self.review['no_faces_reason'] = 'Synthetic manual session roll call'
        saved = self.flow.save(self.actor, self.review, complete=True)
        self.flow.finalize(self.actor, saved['review_id'], saved['revision'], reason=self.finalization_reason)
        self.assertIsNotNone(self.flow.session.final_rows)


class RecognitionSemanticTests(unittest.TestCase):
    def setUp(self):
        self.http = checks.load(checks.FIXTURES / 'http/valid.json')
        self.example = deepcopy(next(e for e in self.http if e['path'] == '/results/{result_id}' and e['status'] == '200'))
        self.event = checks.load(checks.FIXTURES / 'kafka/valid/recognition.completed.json')
        self.event['payload']['result_id'] = self.example['body']['result_id']
        self.job = deepcopy(next(e['body'] for e in self.http if e['id'] == 'job-completed'))
        self.job['result_id'] = self.example['body']['result_id']

    def test_duplicate_detection_ids_rejected_identical_or_different_without_normalization(self):
        for identical in (True, False):
            changed = deepcopy(self.example)
            detection = deepcopy(changed['body']['detections'][0 if identical else 1])
            detection['detection_id'] = changed['body']['detections'][0]['detection_id']
            changed['body']['detections'].append(detection)
            before = deepcopy(changed)
            with self.subTest(identical=identical), self.assertRaises(ValidationError):
                checks.validate_http(changed)
            self.assertEqual(changed, before)
            for consumer in (True, False):
                with self.assertRaises(ValidationError):
                    checks.validate_recognition_completion(self.event, changed['body'], self.job, consumer=consumer)

    def test_malformed_outcomes_detections_candidates_and_required_fields(self):
        body = self.example['body']
        mutations = []
        for value in ('', 'COMPLETE', 'known', None, True, {}):
            mutations.append(dict(deepcopy(body), outcome=value))
        for value in (None, {}, 'no-faces', [None], [{}], [{'detection_id': 'face'}]):
            mutations.append(dict(deepcopy(body), detections=value))
        for field in body:
            changed = deepcopy(body)
            changed.pop(field)
            mutations.append(changed)
        for field, values in {'detection_id': ['', 'id\n', None], 'assessment': ['', 'duplicate', 'missing', 'known', None], 'candidates': [None, {}, [''], [None], ['SYN-001', 'SYN-001']]}.items():
            for value in values:
                changed = deepcopy(body)
                changed['detections'][0][field] = value
                mutations.append(changed)
        for field in ('detection_id', 'assessment', 'candidates'):
            changed = deepcopy(body)
            changed['detections'][0].pop(field)
            mutations.append(changed)
        for i, value in enumerate(mutations):
            with self.subTest(case=i), self.assertRaises(ValidationError):
                checks.validate_http(dict(self.example, body=value))

    def test_outcome_payload_inconsistency_and_cross_boundary_mismatches(self):
        for value in (dict(deepcopy(self.example['body']), outcome='failed'),
                      dict(deepcopy(self.example['body']), error_code='inference_failed')):
            with self.assertRaises(ValidationError):
                checks.validate_http(dict(self.example, body=value))
        checks.validate_recognition_completion(self.event, self.example['body'], self.job)
        for field in ('outcome', 'result_id', 'job_id', 'session_id', 'snapshot_id', 'roster_version'):
            event = deepcopy(self.event)
            event['payload'][field] = 'failed' if field == 'outcome' else 2 if field == 'roster_version' else 'synthetic-other'
            with self.subTest(field=field), self.assertRaises(ValueError):
                checks.validate_recognition_completion(event, self.example['body'], self.job)
        event = deepcopy(self.event)
        event['correlation_id'] = 'synthetic-other'
        with self.assertRaises(ValueError):
            checks.validate_recognition_completion(event, self.example['body'], self.job)
        compatible = deepcopy(self.event)
        compatible['schema_version'] = '1.1.0'
        compatible['payload']['processing_mode'] = 'batch'
        checks.validate_recognition_completion(compatible, self.example['body'], self.job, consumer=True)

    def test_rejected_result_leaves_previous_result_review_and_audit_intact(self):
        scenario = HttpWorkflowTests()
        scenario.setUp()
        scenario.completed()
        saved = scenario.flow.save(scenario.actor, scenario.review, complete=True)
        previous = deepcopy(scenario.flow.result)
        bad = deepcopy(previous)
        bad['detections'].append(deepcopy(bad['detections'][0]))
        with self.assertRaises(ValidationError):
            scenario.flow.receive(scenario.event, bad, scenario.job)
        self.assertEqual(scenario.flow.result, previous)
        self.assertEqual(scenario.flow.review(scenario.actor)['review_id'], saved['review_id'])
        self.assertEqual(scenario.flow.session.audit, [])


class HttpValidationRegressionTests(unittest.TestCase):
    def setUp(self):
        self.http = checks.load(checks.FIXTURES / 'http/valid.json')

    def test_request_correlation_must_match_and_supports_matching_optional_body(self):
        for example in (e for e in self.http if e['direction'] == 'request'):
            changed = deepcopy(example)
            changed['body']['correlation_id'] = changed['request_parameters']['X-Correlation-ID']
            checks.validate_http(changed)
            changed['body']['correlation_id'] = 'synthetic-different'
            with self.subTest(path=example['path']), self.assertRaises(ValueError):
                checks.validate_http(changed)

    def test_response_header_echoes_valid_request_on_success_and_errors(self):
        result = deepcopy(next(e for e in self.http if e['path'] == '/results/{result_id}' and e.get('status') == '200'))
        result['request_parameters']['X-Correlation-ID'] = 'synthetic-poll'
        result['response_headers']['X-Correlation-ID'] = 'synthetic-poll'
        self.assertNotEqual(result['body']['correlation_id'], 'synthetic-poll')
        checks.validate_http(result)
        for status in ('200', '400', '403'):
            example = deepcopy(next(e for e in self.http if e.get('status') == status))
            checks.validate_http(example)
            example['response_headers']['X-Correlation-ID'] = 'synthetic-different'
            if 'code' in example['body']:
                example['body']['correlation_id'] = 'synthetic-different'
            with self.subTest(status=status), self.assertRaisesRegex(ValueError, 'header mismatch'):
                checks.validate_http(example)

    def test_http_400_for_missing_or_invalid_request_correlation(self):
        for suffix in ('missing', 'invalid'):
            example = next(e for e in self.http if e['id'] == f'attendance-create-session-400-{suffix}-correlation')
            checks.validate_http(example)
            for response_id in (None, 'bad id', 'synthetic-different'):
                changed = deepcopy(example)
                if response_id is None:
                    changed['response_headers'].clear()
                else:
                    changed['response_headers']['X-Correlation-ID'] = response_id
                with self.subTest(suffix=suffix, response_id=response_id), self.assertRaises((ValueError, ValidationError)):
                    checks.validate_http(changed)
            for status in ('201', '403'):
                changed = deepcopy(next(e for e in self.http if e['path'] == '/sessions' and e.get('status') == status))
                changed['request_parameters'] = deepcopy(example['request_parameters'])
                with self.subTest(suffix=suffix, status=status), self.assertRaises((ValueError, ValidationError)):
                    checks.validate_http(changed)

    def test_real_jsonschema_validator_rejects_newlines_on_all_id_uses(self):
        schema = {'$ref': 'https://cirrus.invalid/contracts/common/v1.json#/$defs/Id'}
        for value in ('synthetic-id\n', 'synthetic-id\r\n', 'synthetic-id\r', '\nsynthetic-id', 'a' * 65):
            with self.subTest(value=repr(value)), self.assertRaises(ValidationError):
                checks.validator(schema).validate(value)
        checks.validator(schema).validate('synthetic-id')
        for example in self.http:
            for name in example['request_parameters']:
                if name == 'X-Correlation-ID' and example.get('status') == '400':
                    continue  # Invalid request correlation is intentional on these responses.
                changed = deepcopy(example)
                changed['request_parameters'][name] += '\n'
                with self.subTest(path=example['path'], field=name), self.assertRaises(ValidationError):
                    checks.validate_http(changed)

    def test_kafka_newline_identifiers_fail_producers_and_compatible_consumers(self):
        for path in (checks.FIXTURES / 'kafka/valid').glob('*.json'):
            event = checks.load(path)
            for validate in (checks.validate_producer_event, checks.validate_consumer_event):
                for field in ('event_id', 'correlation_id'):
                    changed = deepcopy(event)
                    changed[field] += '\n'
                    with self.subTest(topic=path.stem, policy=validate.__name__, field=field), self.assertRaises(ValidationError):
                        validate(path.stem, changed)

    def test_bad_revisions_duplicate_decisions_and_missing_reasons_rejected(self):
        for example in (e for e in self.http if e['direction'] == 'request' and 'expected_revision' in e['body']):
            for revision in (0, -1, '1', None, True, 1.5):
                changed = deepcopy(example)
                changed['body']['expected_revision'] = revision
                with self.subTest(path=example['path'], revision=revision), self.assertRaises(ValidationError):
                    checks.validate_http(changed)
        review = deepcopy(next(e for e in self.http if e['path'].endswith('/reviews') and e['direction'] == 'request'))
        review['body']['decisions'].append(deepcopy(review['body']['decisions'][0]))
        with self.assertRaises(ValidationError):
            checks.validate_http(review)
        for path in ('/sessions/{session_id}/reviews', '/sessions/{session_id}/finalizations'):
            example = deepcopy(next(e for e in self.http if e['path'] == path and e['direction'] == 'request'))
            example['body'].pop('reason')
            with self.assertRaises(ValidationError):
                checks.validate_http(example)

    def test_server_official_flags_and_service_only_create_permissions(self):
        example = deepcopy(next(e for e in self.http if e['path'] == '/modules/{module_id}/rosters/current' and e['status'] == '200'))
        for flag in ('official', 'current'):
            invalid = deepcopy(example)
            invalid['body'][flag] = False
            with self.subTest(flag=flag), self.assertRaises(ValidationError):
                checks.validate_http(invalid)
        for service in ('auth', 'students', 'recognition', 'attendance', 'notifications'):
            for methods in checks.http_spec(service)['paths'].values():
                for operation in methods.values():
                    self.assertTrue(operation['x-authorization']['required_permission'])
                    self.assertTrue(operation['x-authorization']['scope_source'])
        for service, path, permission in (('recognition', '/jobs', 'recognition.process'), ('notifications', '/requests', 'notifications.deliver')):
            auth = checks.http_spec(service)['paths'][path]['post']['x-authorization']
            self.assertEqual(auth['allowed_roles'], ['worker'])
            self.assertTrue(auth['service_only'])
            self.assertEqual(auth['required_permission'], permission)
