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


class KafkaCompatibilityTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.events = {topic: checks.load(checks.FIXTURES / f'kafka/valid/{topic}.json') for topic in TOPICS}

    def test_photo_key_distributes_photos_within_one_session(self):
        first = deepcopy(self.events['photo.stored'])
        second = deepcopy(first)
        second['event_id'] = 'synthetic-second-event'
        second['payload']['photo_id'] = 'synthetic-second-photo'
        self.assertEqual(first['payload']['session_id'], second['payload']['session_id'])
        self.assertEqual(checks.partition_key('photo.stored', first), 'synthetic-photo')
        self.assertEqual(checks.partition_key('photo.stored', second), 'synthetic-second-photo')
        self.assertEqual(checks.producer_schema('photo.stored')['x-kafka-key'], 'photo_id')

    def test_other_three_business_topics_keep_session_key(self):
        for topic in ('recognition.completed', 'attendance.generated', 'notification.requested'):
            with self.subTest(topic=topic):
                self.assertEqual(checks.partition_key(topic, self.events[topic]), 'synthetic-session')
                self.assertEqual(checks.producer_schema(topic)['x-kafka-key'], 'session_id')

    def test_key_selection_is_stable_on_retries_without_changing_event_identity(self):
        for topic in sorted(TOPICS - {'delivery.failed'}):
            original = deepcopy(self.events[topic])
            expected_key = checks.partition_key(topic, original)
            for _ in range(3):
                retry = deepcopy(original)
                with self.subTest(topic=topic):
                    self.assertEqual(checks.partition_key(topic, retry), expected_key)
                    self.assertEqual(retry['event_id'], original['event_id'])
                    self.assertEqual(retry, original)
        with self.assertRaises(ValueError):
            checks.partition_key('delivery.failed', self.events['delivery.failed'])

    def test_existing_v1_fixtures_pass_both_policies_and_producer_remains_strict(self):
        for topic, event in self.events.items():
            with self.subTest(topic=topic):
                checks.validate_producer_event(topic, event)
                checks.validate_consumer_event(topic, event)
                for version in ('1.1.0', '1.0.1'):
                    changed = deepcopy(event)
                    changed['schema_version'] = version
                    with self.assertRaises(ValidationError):
                        checks.validate_producer_event(topic, changed)
                changed = deepcopy(event)
                changed['payload']['processing_ms'] = 12
                with self.assertRaises(ValidationError):
                    checks.validate_producer_event(topic, changed)
                with self.assertRaises(ValidationError):
                    checks.validate_event(topic, changed)  # Legacy entry point stays strict.

    def test_compatible_consumer_fixture_is_not_a_valid_current_producer_event(self):
        for example in checks.load(checks.FIXTURES / 'kafka/consumer/compatible.json'):
            checks.validate_consumer_event(example['topic'], example['event'])
            with self.assertRaises(ValidationError):
                checks.validate_producer_event(example['topic'], example['event'])

    def test_consumer_accepts_compatible_versions_and_ignorable_metadata(self):
        for topic, event in self.events.items():
            for version in ('1.0.0', '1.1.0', '1.0.1', '1.29.123'):
                changed = deepcopy(event)
                changed['schema_version'] = version
                changed['payload'].update(processing_ms=12, processing_mode='batch', dry_run=True, optional_counter=None)
                before = deepcopy(changed)
                with self.subTest(topic=topic, version=version):
                    checks.validate_consumer_event(topic, changed)
                    self.assertEqual(changed, before)

    def test_consumer_accepts_safe_optional_processing_mode_but_producer_stays_strict(self):
        for topic, event in self.events.items():
            for mode in ('batch', 'streaming', 'micro-batch'):
                changed = deepcopy(event)
                changed['schema_version'] = '1.1.0'
                changed['payload']['processing_mode'] = mode
                with self.subTest(topic=topic, mode=mode):
                    checks.validate_consumer_event(topic, changed)
                    # Check the unknown field independently of the producer version gate.
                    changed['schema_version'] = '1.0.0'
                    with self.assertRaises(ValidationError):
                        checks.validate_producer_event(topic, changed)

    def test_consumer_rejects_sensitive_or_unstructured_extension_strings(self):
        values = ('secret_marker', 'access-token', 'api_key', 'embedding_vector', 'photo_bytes',
                  'gh' + 'p_' + 'a' * 30, 'sk_' + 'live_' + 'a' * 24,
                  'a' * 64, 'z' * 65, 'batch\n', 'batch mode', 'bâtch', '',
                  'data:image/example;base64,SYNTHETIC',
                  'https://example.invalid/object?token=synthetic')
        for topic, event in self.events.items():
            for value in values:
                changed = deepcopy(event)
                changed['schema_version'] = '1.1.0'
                changed['payload']['processing_mode'] = value
                with self.subTest(topic=topic, value=value), self.assertRaises(ValidationError):
                    checks.validate_consumer_event(topic, changed)

    def test_consumer_rejects_incompatible_and_malformed_versions(self):
        for topic, event in self.events.items():
            for version in ('2.0.0', '0.9.0', '10.0.0', '1.1', 'v1.1.0', '1.1.0-beta',
                            '1.1.0\n', '1.١.0', '', 1, True, None):
                changed = deepcopy(event)
                changed['schema_version'] = version
                with self.subTest(topic=topic, version=version), self.assertRaises(ValidationError):
                    checks.validate_consumer_event(topic, changed)

    def test_both_policies_keep_envelope_closed_and_all_envelope_fields_required(self):
        for topic, event in self.events.items():
            for validate in (checks.validate_producer_event, checks.validate_consumer_event):
                for field in event:
                    changed = deepcopy(event)
                    changed.pop(field)
                    with self.subTest(topic=topic, policy=validate.__name__, missing=field), self.assertRaises(ValidationError):
                        validate(topic, changed)
                changed = deepcopy(event)
                changed['optional_metadata'] = True
                with self.subTest(topic=topic, policy=validate.__name__), self.assertRaises(ValidationError):
                    validate(topic, changed)

    def test_consumer_preserves_payload_requirements_types_and_topic_binding(self):
        for topic, event in self.events.items():
            for field in event['payload']:
                for remove in (True, False):
                    changed = deepcopy(event)
                    changed['schema_version'] = '1.1.0'
                    changed['payload']['processing_ms'] = 12
                    if remove:
                        changed['payload'].pop(field)
                    else:
                        changed['payload'][field] = {}  # Invalid scalar or incomplete object_ref.
                    with self.subTest(topic=topic, field=field, missing=remove), self.assertRaises(ValidationError):
                        checks.validate_consumer_event(topic, changed)
            for field in ('event_id', 'event_type', 'correlation_id', 'occurred_at', 'payload'):
                changed = deepcopy(event)
                changed[field] = []
                with self.subTest(topic=topic, field=field), self.assertRaises(ValidationError):
                    checks.validate_consumer_event(topic, changed)
            changed = deepcopy(event)
            changed['event_type'] = 'another.topic'
            with self.assertRaises(ValidationError):
                checks.validate_consumer_event(topic, changed)

    def test_sensitive_extension_names_rejected_even_with_scalar_values(self):
        names = ('photo_bytes', 'image_base64', 'embeddings', 'face_vector', 'password', 'token',
                 'api_key', 'access_key', 'secret', 'authorization', 'cookie', 'signed_url',
                 'student_name', 'email', 'roster', 'model_weights', 'original_message',
                 'exception', 'stack_trace', 'faceEmbedding', 'TOKEN', 'tоken', 'optional_counter\n')
        for topic, event in self.events.items():
            for field in names:
                changed = deepcopy(event)
                changed['schema_version'] = '1.1.0'
                changed['payload'][field] = True  # Must fail by NAME, not just by value type.
                with self.subTest(topic=topic, field=field), self.assertRaises(ValidationError):
                    checks.validate_consumer_event(topic, changed)

    def test_innocuous_extension_names_cannot_carry_sensitive_text_binary_vectors_or_nested_secrets(self):
        values = ('SYNTHETIC-SECRET-MARKER', 'data:image/example;base64,SYNTHETIC',
                  'https://example.invalid/object?token=synthetic', b'SYNTHETIC-BINARY-MARKER',
                  [1, 2], {'token': 'SYNTHETIC-MARKER'}, {'safe': {'embeddings': [1, 2]}},
                  1.5, 9007199254740992)
        for topic, event in self.events.items():
            for value in values:
                changed = deepcopy(event)
                changed['schema_version'] = '1.1.0'
                changed['payload']['optional_metadata'] = value
                with self.subTest(topic=topic, value_type=type(value).__name__), self.assertRaises(ValidationError):
                    checks.validate_consumer_event(topic, changed)

    def test_consumer_keeps_swift_reference_objects_closed(self):
        for field, value in (('image_bytes', True), ('optional_metadata', {'token': 'SYNTHETIC'}),
                             ('optional_counter', 1)):
            changed = deepcopy(self.events['photo.stored'])
            changed['schema_version'] = '1.1.0'
            changed['payload']['object_ref'][field] = value
            with self.subTest(field=field), self.assertRaises(ValidationError):
                checks.validate_consumer_event('photo.stored', changed)

    def test_consumer_preserves_review_and_dlq_semantic_constraints(self):
        for field, value in (('state', 'review_required'), ('review_id', ''), ('export_version', 2)):
            changed = deepcopy(self.events['attendance.generated'])
            changed['schema_version'] = '1.1.0'
            changed['payload'][field] = value
            with self.subTest(field=field), self.assertRaises(ValidationError):
                checks.validate_consumer_event('attendance.generated', changed)
        changed = deepcopy(self.events['delivery.failed'])
        changed['schema_version'] = '1.1.0'
        changed['payload']['consumer'] = 'attendance'  # photo.stored belongs to recognition.
        with self.assertRaises(ValidationError):
            checks.validate_consumer_event('delivery.failed', changed)

    def test_unknown_topics_do_not_select_files_or_trust_event_type(self):
        for topic in ('unknown', '../../common/v1', 'photo.stored.recognition.dlq'):
            for validate in (checks.validate_producer_event, checks.validate_consumer_event):
                with self.subTest(topic=topic, policy=validate.__name__), self.assertRaises(ValueError):
                    validate(topic, self.events['photo.stored'])
