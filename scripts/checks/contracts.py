"""Offline S01-08 JSON Schema / OpenAPI example checks. No running services."""
import csv
from copy import deepcopy
from datetime import datetime
from functools import cache
import io
import json
from pathlib import Path

from jsonschema import Draft202012Validator, FormatChecker, ValidationError
from referencing import Registry, Resource

ROOT = Path(__file__).resolve().parents[2]
CONTRACTS = ROOT / 'contracts'
FIXTURES = ROOT / 'tests' / 'fixtures' / 'contracts'
FORMATS = FormatChecker()
EVENT_TOPICS = frozenset({'photo.stored', 'recognition.completed', 'attendance.generated',
                          'notification.requested', 'delivery.failed'})
CONSUMER_POLICY = 'https://cirrus.invalid/contracts/kafka/consumer-v1.policy.schema.json'


@FORMATS.checks('date-time', raises=(ValueError, TypeError))
def utc_timestamp(value):
    if not isinstance(value, str):
        return True  # Type and UTC-Z pattern are separate schema constraints.
    return datetime.fromisoformat(value).utcoffset() is not None


def load(path):
    return json.loads(path.read_text(encoding='utf-8'))


def schema_paths():
    return [CONTRACTS / 'common/v1.json', CONTRACTS / 'kafka/consumer-v1.policy.schema.json',
            *sorted((CONTRACTS / 'kafka/v1').glob('*.json'))]


@cache
def registry():
    # No retrieve callback: unknown references fail closed, without network I/O.
    resources = []
    for path in schema_paths():
        schema = load(path)
        resources.append((schema['$id'], Resource.from_contents(schema)))
    return Registry().with_resources(resources)


def validator(schema):
    return Draft202012Validator(schema, registry=registry(), format_checker=FORMATS)


@cache
def http_spec(service):
    return load(CONTRACTS / 'http' / 'v1' / f'{service}.openapi.json')


def response_definition(spec, response):
    if '$ref' not in response:
        return response
    prefix = '#/components/responses/'
    if not response['$ref'].startswith(prefix):
        raise ValueError('Only local component response references are supported')
    return spec['components']['responses'][response['$ref'][len(prefix):]]


def validate_http(example):
    spec = http_spec(example['service'])
    operation = spec['paths'][example['path']][example['method']]
    is_response = example['direction'] == 'response'
    parameters = example['request_parameters']
    invalid_correlation = False
    for parameter in operation['parameters']:
        name = parameter['name']
        if name == 'X-Correlation-ID' and is_response and example['status'] == '400':
            invalid_correlation = (
                name not in parameters or not validator(parameter['schema']).is_valid(parameters[name])
            )
            if invalid_correlation:
                continue
        if name not in parameters:
            if parameter.get('required'):
                raise ValueError(f'Missing required parameter: {name}')
        else:
            validator(parameter['schema']).validate(parameters[name])
    if example['direction'] == 'request':
        content = operation['requestBody']['content']
    else:
        response = response_definition(spec, operation['responses'][example['status']])
        content = response['content']
        for name, header in response['headers'].items():
            if name not in example['response_headers']:
                raise ValueError(f'Missing response header: {name}')
            validator(header['schema']).validate(example['response_headers'][name])
    validator(content[example['media_type']]['schema']).validate(example['body'])
    value = example['body']
    if is_response:
        response_id = example['response_headers']['X-Correlation-ID']
        if invalid_correlation:
            if value['code'] != 'validation_error':
                raise ValueError('Invalid request correlation requires HTTP 400 validation_error')
        elif response_id != parameters['X-Correlation-ID']:
            raise ValueError('Request/response correlation header mismatch')
    if isinstance(value, dict):
        if example['direction'] == 'request' and 'correlation_id' in value:
            if value['correlation_id'] != example['request_parameters']['X-Correlation-ID']:
                raise ValueError('HTTP 400: request header/body correlation mismatch')
        if example['direction'] == 'response' and example['service'] == 'recognition' and example['path'] == '/results/{result_id}' and example['status'] == '200':
            unique_ids(value['detections'], 'detection_id')
        if example['direction'] == 'response' and 'code' in value:
            if value['correlation_id'] != example['response_headers']['X-Correlation-ID']:
                raise ValueError('Error body/response header correlation mismatch')
        # JSON Schema uniqueItems cannot enforce uniqueness by one property.
        for name, key in (('decisions', 'student_id'), ('resolutions', 'detection_id')):
            if name in value:
                unique_ids(value[name], key)


def unique_ids(rows, key):
    ids = [row[key] for row in rows]
    if len(ids) != len(set(ids)):
        raise ValidationError(f'Duplicate {key}; input must not be normalized')


def validate_recognition_completion(event, result, job, *, consumer=False):
    """Offline boundary check after a protected REST fetch, before any effects.

    Kafka keeps references only. The worker/consumer must validate the retrieved
    result too; a schema-valid envelope alone cannot establish its semantics.
    No normalization, persistence, authentication or network calls here.
    """
    (validate_consumer_event if consumer else validate_producer_event)('recognition.completed', event)
    validator(http_spec('recognition')['paths']['/results/{result_id}']['get']['responses']['200']['content']['application/json']['schema']).validate(result)
    validator(http_spec('recognition')['paths']['/jobs/{job_id}']['get']['responses']['200']['content']['application/json']['schema']).validate(job)
    unique_ids(result['detections'], 'detection_id')
    for name in ('result_id', 'job_id', 'session_id', 'snapshot_id', 'roster_version', 'outcome'):
        if event['payload'][name] != result[name]:
            raise ValueError(f'Recognition completion/result mismatch: {name}')
    for name in ('result_id', 'job_id', 'session_id', 'snapshot_id', 'roster_version', 'photo_id', 'correlation_id'):
        if job[name] != result[name]:
            raise ValueError(f'Recognition job/result mismatch: {name}')
    if job['status'] != result['outcome'] or event['correlation_id'] != result['correlation_id']:
        raise ValueError('Recognition outcome or original upload correlation mismatch')


@cache
def producer_schema(topic):
    # Caller selects schema from subscribed topic, never from untrusted event_type.
    if topic not in EVENT_TOPICS:
        raise ValueError('Unknown Kafka contract topic')
    return load(CONTRACTS / 'kafka/v1' / f'{topic}.schema.json')


@cache
def consumer_schema(topic):
    """Derive a separate reader schema; never mutate the strict producer contract.

    Only version and unknown TOP-LEVEL payload metadata are relaxed. Existing
    required fields, nested Swift references, enums and DLQ conditions stay intact.
    """
    schema = deepcopy(producer_schema(topic))
    schema['$id'] = schema['$id'].replace('.schema.json', '.consumer.schema.json')
    schema['properties']['schema_version'] = {'$ref': CONSUMER_POLICY + '#/$defs/Version'}
    payload = schema['properties']['payload']
    payload['additionalProperties'] = {'$ref': CONSUMER_POLICY + '#/$defs/ExtensionValue'}
    payload['propertyNames'] = {'anyOf': [
        {'enum': list(payload['properties'])},
        {'$ref': CONSUMER_POLICY + '#/$defs/ExtensionName'},
    ]}
    return schema


def validate_producer_event(topic, event):
    validator(producer_schema(topic)).validate(event)


def validate_consumer_event(topic, event):
    validator(consumer_schema(topic)).validate(event)


def validate_event(topic, event):
    """Backward-compatible name for STRICT producer validation, never a reader."""
    validate_producer_event(topic, event)


def partition_key(topic, event):
    """Offline contract helper; no producer, partitioner or retry is implemented."""
    validate_producer_event(topic, event)
    field = producer_schema(topic).get('x-kafka-key')
    if field is None:
        raise ValueError('No business-topic partition key contract for this topic')
    return event['payload'][field]


def check_csv(value, roster, decisions):
    """Check the synthetic fixture's row semantics, beyond the OpenAPI header pattern."""
    rows = list(csv.DictReader(io.StringIO(value)))
    expected = [dict(student, status=decisions[student['student_id']]) for student in roster]
    if rows != expected:
        raise ValueError('CSV differs from reviewed roster order, names or P/A decisions')


def validate():
    for path in schema_paths():
        Draft202012Validator.check_schema(load(path))
    for topic in EVENT_TOPICS:
        Draft202012Validator.check_schema(consumer_schema(topic))
    for path in sorted((CONTRACTS / 'http' / 'v1').glob('*.json')):
        spec = load(path)
        for operations in spec['paths'].values():
            for operation in operations.values():
                for parameter in operation['parameters']:
                    Draft202012Validator.check_schema(parameter['schema'])
                contents = [response_definition(spec, r)['content'] for r in operation['responses'].values()]
                if 'requestBody' in operation:
                    contents.append(operation['requestBody']['content'])
                for content in contents:
                    for media in content.values():
                        Draft202012Validator.check_schema(media['schema'])
                        for example in media.get('examples', {}).values():
                            validator(media['schema']).validate(example['value'])
    for example in load(FIXTURES / 'http' / 'valid.json'):
        validate_http(example)
    for path in sorted((FIXTURES / 'kafka' / 'valid').glob('*.json')):
        event = load(path)
        validate_producer_event(path.stem, event)
        validate_consumer_event(path.stem, event)
        if path.stem != 'delivery.failed':
            partition_key(path.stem, event)
    for example in load(FIXTURES / 'kafka/consumer/compatible.json'):
        validate_consumer_event(example['topic'], example['event'])


if __name__ == '__main__':
    validate()
    print('PASS: S01-08 HTTP, strict Kafka producers, compatible consumers and topic keys (offline)')
