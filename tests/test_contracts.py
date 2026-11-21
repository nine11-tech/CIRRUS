"""S01-08 schema acceptance and adversarial synthetic contract examples."""
from copy import deepcopy
import importlib.util
import json
from pathlib import Path
import re
import unittest

from jsonschema import ValidationError

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('contract_checks', ROOT / 'scripts/checks/contracts.py')
checks = importlib.util.module_from_spec(spec)
spec.loader.exec_module(checks)
SERVICES = {'auth', 'students', 'recognition', 'attendance', 'notifications'}
TOPICS = {'photo.stored', 'recognition.completed', 'attendance.generated', 'notification.requested', 'delivery.failed'}


class ContractTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.http = checks.load(checks.FIXTURES / 'http/valid.json')
        cls.events = {topic: checks.load(checks.FIXTURES / f'kafka/valid/{topic}.json') for topic in TOPICS}

    def test_all_schemas_and_positive_examples(self):
        checks.validate()

    def test_five_openapi_documents_have_security_parameters_errors_and_examples(self):
        files = {p.name.removesuffix('.openapi.json') for p in (checks.CONTRACTS / 'http/v1').glob('*.json')}
        self.assertEqual(files, SERVICES)
        operation_ids = set()
        for service in sorted(SERVICES):
            doc = checks.http_spec(service)
            self.assertEqual(doc['openapi'], '3.1.0')
            self.assertEqual(doc['info']['version'], '1.0.0')
            self.assertEqual(doc['security'], [{'KeystoneToken': []}])
            self.assertEqual(doc['components']['securitySchemes']['KeystoneToken']['scheme'], 'bearer')
            for path, methods in doc['paths'].items():
                for method, operation in methods.items():
                    with self.subTest(service=service, path=path, method=method):
                        self.assertNotIn(operation['operationId'], operation_ids)
                        operation_ids.add(operation['operationId'])
                        self.assertNotIn('security', operation)  # Cannot disable global token requirement.
                        self.assertTrue(operation['x-authorization']['allowed_roles'])
                        names = {p['name'] for p in operation['parameters'] if p['required']}
                        self.assertIn('X-Correlation-ID', names)
                        self.assertTrue(set(re.findall(r'{([^}]+)}', path)) <= names)
                        if method != 'get':
                            self.assertIn('Idempotency-Key', names)
                        self.assertTrue({'400', '401', '403', '404', '409', '412', '422', '429', '503'} <= set(operation['responses']))
                        examples = [e for e in self.http if (e['service'], e['path'], e['method']) == (service, path, method)]
                        self.assertTrue(any(e['direction'] == 'response' and e['status'].startswith('2') for e in examples))
                        if 'requestBody' in operation:
                            self.assertTrue(any(e['direction'] == 'request' for e in examples))

    def test_invalid_http_fixtures_are_rejected(self):
        for example in checks.load(checks.FIXTURES / 'http/invalid.json'):
            with self.subTest(example=example['id']):
                with self.assertRaises((ValidationError, ValueError)):
                    checks.validate_http(example)

    def test_http_correlation_ids_and_path_ids_are_required_and_constrained(self):
        example = next(e for e in self.http if e['service'] == 'attendance' and e['method'] == 'get')
        for field in ('X-Correlation-ID', 'session_id'):
            invalid = deepcopy(example)
            invalid['request_parameters'].pop(field)
            with self.subTest(missing=field), self.assertRaises(ValueError):
                checks.validate_http(invalid)
            for value in ('', '../other', 'with space', 123):
                invalid = deepcopy(example)
                invalid['request_parameters'][field] = value
                with self.subTest(field=field, value=value), self.assertRaises(ValidationError):
                    checks.validate_http(invalid)

    def test_http_mutations_require_idempotency_key_and_responses_require_correlation(self):
        example = deepcopy(next(e for e in self.http if e['direction'] == 'request'))
        example['request_parameters'].pop('Idempotency-Key')
        with self.assertRaises(ValueError):
            checks.validate_http(example)
        example = deepcopy(next(e for e in self.http if e['direction'] == 'response'))
        example['response_headers'] = {}
        with self.assertRaises(ValueError):
            checks.validate_http(example)

    def test_every_event_envelope_field_is_required(self):
        for topic, event in self.events.items():
            for field in ('event_id', 'event_type', 'schema_version', 'correlation_id', 'occurred_at', 'payload'):
                invalid = deepcopy(event)
                invalid.pop(field)
                with self.subTest(topic=topic, field=field), self.assertRaises(ValidationError):
                    checks.validate_event(topic, invalid)

    def test_invalid_event_fixtures_and_malformed_json_are_rejected(self):
        for path in (checks.FIXTURES / 'kafka/invalid').glob('*.json'):
            topic = path.name.split('.missing-')[0].split('.unsupported-')[0]
            with self.subTest(path=path.name), self.assertRaises(ValidationError):
                checks.validate_event(topic, checks.load(path))
        with self.assertRaises(json.JSONDecodeError):
            checks.load(checks.FIXTURES / 'kafka/invalid/malformed.json.txt')

    def test_event_types_versions_identifiers_and_timestamps_are_validated(self):
        for topic, event in self.events.items():
            for field, values in {
                    'event_type': ['wrong.topic'], 'schema_version': ['1.1.0', '2.0.0', 1],
                    'event_id': ['', '../id', 'a' * 65, None], 'correlation_id': ['', 'with space', 42],
                    'occurred_at': ['yesterday', '2026-13-01T10:00:00Z', '2026-01-01T25:00:00Z', '2026-01-01T10:00:00']}.items():
                for value in values:
                    invalid = deepcopy(event)
                    invalid[field] = value
                    with self.subTest(topic=topic, field=field, value=value), self.assertRaises(ValidationError):
                        checks.validate_event(topic, invalid)

    def test_payload_required_fields_and_object_reference_are_validated(self):
        for topic, event in self.events.items():
            for field in event['payload']:
                invalid = deepcopy(event)
                invalid['payload'].pop(field)
                with self.subTest(topic=topic, field=field), self.assertRaises(ValidationError):
                    checks.validate_event(topic, invalid)
        for field in ('container', 'object_id', 'etag'):
            invalid = deepcopy(self.events['photo.stored'])
            invalid['payload']['object_ref'][field] = 'https://example.invalid/public?token=synthetic'
            with self.subTest(reference=field), self.assertRaises(ValidationError):
                checks.validate_event('photo.stored', invalid)

    def test_unexpected_and_sensitive_event_fields_are_rejected_at_every_object_boundary(self):
        for topic, event in self.events.items():
            for location in ('envelope', 'payload'):
                for field in ('photo_bytes', 'image_base64', 'embeddings', 'password', 'token', 'student_name', 'unexpected'):
                    invalid = deepcopy(event)
                    target = invalid if location == 'envelope' else invalid['payload']
                    target[field] = 'SYNTHETIC-FORBIDDEN-MARKER'
                    with self.subTest(topic=topic, location=location, field=field), self.assertRaises(ValidationError):
                        checks.validate_event(topic, invalid)
        invalid = deepcopy(self.events['photo.stored'])
        invalid['payload']['object_ref']['image_bytes'] = 'SYNTHETIC-FORBIDDEN-MARKER'
        with self.assertRaises(ValidationError):
            checks.validate_event('photo.stored', invalid)

    def test_only_finalized_reviewed_attendance_can_be_announced(self):
        for field, value in [('state', 'review_required'), ('state', 'draft'), ('review_id', ''), ('export_version', 2)]:
            invalid = deepcopy(self.events['attendance.generated'])
            invalid['payload'][field] = value
            with self.subTest(field=field), self.assertRaises(ValidationError):
                checks.validate_event('attendance.generated', invalid)

    def test_dlq_source_consumer_pair_and_minimized_payload(self):
        event = deepcopy(self.events['delivery.failed'])
        event['payload']['consumer'] = 'attendance'
        with self.assertRaises(ValidationError):
            checks.validate_event('delivery.failed', event)
        for field in ('original_message', 'exception', 'stack_trace'):
            event = deepcopy(self.events['delivery.failed'])
            event['payload'][field] = 'SYNTHETIC-FORBIDDEN-MARKER'
            with self.subTest(field=field), self.assertRaises(ValidationError):
                checks.validate_event('delivery.failed', event)

    def test_recognition_results_keep_known_unknown_duplicate_ambiguous_and_missing_distinct(self):
        example = next(e for e in self.http if e['service'] == 'recognition' and e['path'] == '/results/{result_id}' and e['status'] == '200')
        body = example['body']
        self.assertEqual([d['assessment'] for d in body['detections']], ['reliable', 'unknown', 'reliable', 'ambiguous'])
        for assessment, candidates in [('unknown', ['SYN-001']), ('reliable', []), ('ambiguous', ['SYN-001'])]:
            invalid = deepcopy(example)
            invalid['body']['detections'][0].update(assessment=assessment, candidates=candidates)
            with self.subTest(assessment=assessment), self.assertRaises(ValidationError):
                checks.validate_http(invalid)
        draft = next(e['body'] for e in self.http if e['path'].endswith('/reconciliation') and e['status'] == '200')
        self.assertTrue(draft['review_required'])
        self.assertNotIn('A', [r['proposed_status'] for r in draft['rows']])

    def test_review_cannot_spoof_actor_and_requires_reasoned_individual_decisions(self):
        example = next(e for e in self.http if e['path'].endswith('/reviews') and e['direction'] == 'request')
        for field in ('reviewer_id', 'reviewed_at'):
            invalid = deepcopy(example)
            invalid['body'][field] = 'synthetic-spoof'
            with self.subTest(field=field), self.assertRaises(ValidationError):
                checks.validate_http(invalid)
        for field, value in [('reason', ''), ('status', 'AUTO_A')]:
            invalid = deepcopy(example)
            invalid['body']['decisions'][0][field] = value
            with self.subTest(field=field), self.assertRaises(ValidationError):
                checks.validate_http(invalid)

    def test_roster_review_draft_and_csv_examples_are_consistent(self):
        roster = next(e['body']['students'] for e in self.http if e['service'] == 'students' and e['path'] == '/rosters/{snapshot_id}' and e['status'] == '200')
        review = next(e['body'] for e in self.http if e['path'].endswith('/reviews') and e['direction'] == 'request')
        draft = next(e['body'] for e in self.http if e['path'].endswith('/reconciliation') and e['status'] == '200')
        csv = next(e['body'] for e in self.http if e['path'].endswith('/export') and e['status'] == '200')
        self.assertEqual([r['student_id'] for r in draft['rows']], [r['student_id'] for r in roster])
        decisions = {d['student_id']: d['status'] for d in review['decisions']}
        self.assertEqual(len(decisions), len(review['decisions']))
        self.assertEqual(set(decisions), {r['student_id'] for r in roster})
        checks.check_csv(csv, roster, decisions)
        for wrong in (csv.replace(',A\n', ',P\n', 1), '\n'.join(csv.splitlines()[:-1]) + '\n'):
            with self.assertRaises(ValueError):
                checks.check_csv(wrong, roster, decisions)

    def test_local_registry_never_resolves_unknown_remote_resources(self):
        with self.assertRaises(Exception) as failure:
            checks.validator({'$ref': 'https://unresolvable.invalid/unknown.json'}).validate({})
        self.assertIn('Unresolvable', str(failure.exception))
