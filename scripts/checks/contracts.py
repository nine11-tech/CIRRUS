"""Offline S01-08 JSON Schema / OpenAPI example checks. No running services."""
import csv
from datetime import datetime
from functools import cache
import io
import json
from pathlib import Path

from jsonschema import Draft202012Validator, FormatChecker
from referencing import Registry, Resource

ROOT = Path(__file__).resolve().parents[2]
CONTRACTS = ROOT / 'contracts'
FIXTURES = ROOT / 'tests' / 'fixtures' / 'contracts'
FORMATS = FormatChecker()


@FORMATS.checks('date-time', raises=(ValueError, TypeError))
def utc_timestamp(value):
    if not isinstance(value, str):
        return True  # Type and UTC-Z pattern are separate schema constraints.
    return datetime.fromisoformat(value).utcoffset() is not None


def load(path):
    return json.loads(path.read_text(encoding='utf-8'))


@cache
def registry():
    # No retrieve callback: unknown references fail closed, without network I/O.
    resources = []
    for path in [CONTRACTS / 'common' / 'v1.json', *sorted((CONTRACTS / 'kafka' / 'v1').glob('*.json'))]:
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
    for parameter in operation['parameters']:
        name = parameter['name']
        if name not in example['request_parameters']:
            if parameter.get('required'):
                raise ValueError(f'Missing required parameter: {name}')
        else:
            validator(parameter['schema']).validate(example['request_parameters'][name])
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


def validate_event(topic, event):
    # Caller selects schema from subscribed topic, never from untrusted event_type.
    validator(load(CONTRACTS / 'kafka' / 'v1' / f'{topic}.schema.json')).validate(event)


def check_csv(value, roster, decisions):
    """Check the synthetic fixture's row semantics, beyond the OpenAPI header pattern."""
    rows = list(csv.DictReader(io.StringIO(value)))
    expected = [dict(student, status=decisions[student['student_id']]) for student in roster]
    if rows != expected:
        raise ValueError('CSV differs from reviewed roster order, names or P/A decisions')


def validate():
    for path in [CONTRACTS / 'common' / 'v1.json', *sorted((CONTRACTS / 'kafka' / 'v1').glob('*.json'))]:
        Draft202012Validator.check_schema(load(path))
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
    for example in load(FIXTURES / 'http' / 'valid.json'):
        validate_http(example)
    for path in sorted((FIXTURES / 'kafka' / 'valid').glob('*.json')):
        validate_event(path.stem, load(path))


if __name__ == '__main__':
    validate()
    print('PASS: S01-08 HTTP and Kafka schemas and valid synthetic examples (offline)')
