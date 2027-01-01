"""Closed, bounded, privacy-safe JSON signal schema shared by all five services."""
from datetime import datetime, timezone
import json
import math
import re

from .context import HEX16, HEX32, InvalidTelemetry, hex_id, identifier


SERVICES = frozenset({'auth', 'students', 'recognition', 'attendance', 'notifications'})
ENVIRONMENTS = frozenset({'development', 'test', 'integration'})
OPERATIONS = {
    'auth': frozenset({'http'}),
    'students': frozenset({'http'}),
    'recognition': frozenset({'http', 'recognition.process', 'kafka.publish'}),
    'attendance': frozenset({'http', 'photo.store', 'kafka.publish', 'attendance.reconcile',
                             'attendance.review', 'attendance.finalize', 'pipeline'}),
    'notifications': frozenset({'http', 'notification.dispatch', 'notification.deliver', 'kafka.publish'}),
}
EVENTS = {
    'http.request': 'http', 'photo.stored': 'photo.store', 'photo.published': 'kafka.publish',
    'recognition.processed': 'recognition.process', 'recognition.published': 'kafka.publish',
    'attendance.reconciled': 'attendance.reconcile', 'attendance.reviewed': 'attendance.review',
    'attendance.finalized': 'attendance.finalize', 'pipeline.completed': 'pipeline',
    'notification.dispatched': 'notification.dispatch', 'notification.delivered': 'notification.deliver',
    'kafka.outbox': 'kafka.publish',
    'service.error': None,
}
OUTCOMES = frozenset({'success', 'failure', 'rejected', 'duplicate', 'retry', 'incomplete'})
ERRORS = frozenset({'none', 'validation', 'authorization', 'dependency', 'database',
                    'processing', 'delivery', 'unexpected'})
MAX_LINE = 4096
MAX_DURATION_NS = 86_400_000_000_000
BASE = frozenset({'schema_version', 'timestamp', 'service', 'environment', 'severity', 'event',
                  'correlation_id', 'trace_id', 'span_id', 'parent_span_id', 'operation', 'outcome',
                  'error_category', 'duration_ns', 'signal_id', 'trace_flags'})
ATTRIBUTES = frozenset({'photo_ref', 'session_ref', 'object_ref', 'result_ref', 'review_ref',
                        'finalization_ref', 'event_id', 'http_status', 'attempt', 'present_count', 'absent_count'})


def finite(value, *, maximum=10_000_000_000):
    if type(value) not in (int, float) or not 0 <= value <= maximum or not math.isfinite(value):
        raise InvalidTelemetry('invalid_number')
    return value


def utc(value):
    finite(value, maximum=253_402_300_799)
    try:
        return datetime.fromtimestamp(value, timezone.utc).isoformat(timespec='microseconds').replace('+00:00', 'Z')
    except (OverflowError, ValueError, OSError):
        raise InvalidTelemetry('invalid_timestamp') from None


def seconds(value):
    if (type(value) is not str or len(value) > 27
            or not re.fullmatch(r'\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d{1,6})?Z', value, re.ASCII)):
        raise InvalidTelemetry('invalid_timestamp')
    try:
        return finite(datetime.fromisoformat(value.replace('Z', '+00:00')).timestamp(), maximum=253_402_300_799)
    except (ValueError, OverflowError):
        raise InvalidTelemetry('invalid_timestamp') from None


_UNSET = object()


def labels(service, operation, outcome=_UNSET):
    if type(service) is not str or service not in SERVICES:
        raise InvalidTelemetry('invalid_service')
    if type(operation) is not str or operation not in OPERATIONS[service]:
        raise InvalidTelemetry('invalid_operation')
    if outcome is not _UNSET and (type(outcome) is not str or outcome not in OUTCOMES):
        raise InvalidTelemetry('invalid_outcome')


def validate(record):
    if type(record) is not dict or not BASE <= record.keys() or record.keys() - BASE - ATTRIBUTES:
        raise InvalidTelemetry('invalid_signal_fields')
    if type(record['schema_version']) is not int or record['schema_version'] != 1:
        raise InvalidTelemetry('invalid_signal_version')
    labels(record['service'], record['operation'], record['outcome'])
    if type(record['environment']) is not str or record['environment'] not in ENVIRONMENTS:
        raise InvalidTelemetry('invalid_environment')
    if type(record['event']) is not str or record['event'] not in EVENTS or EVENTS[record['event']] not in (None, record['operation']):
        raise InvalidTelemetry('invalid_event')
    identifier(record['correlation_id'])
    identifier(record['signal_id'])
    hex_id(record['trace_id'], HEX32)
    hex_id(record['span_id'], HEX16)
    if type(record['trace_flags']) is not str or not re.fullmatch('[0-9a-f]{2}', record['trace_flags']):
        raise InvalidTelemetry('invalid_trace_context')
    if record['parent_span_id'] is not None:
        hex_id(record['parent_span_id'], HEX16)
    seconds(record['timestamp'])
    if type(record['duration_ns']) is not int or not 0 <= record['duration_ns'] <= MAX_DURATION_NS:
        raise InvalidTelemetry('invalid_duration')
    category = record['error_category']
    if type(category) is not str or category not in ERRORS:
        raise InvalidTelemetry('invalid_error_category')
    severity = 'ERROR' if record['outcome'] == 'failure' else 'WARN' if record['outcome'] in ('rejected', 'retry', 'incomplete') else 'INFO'
    if record['severity'] != severity or (record['outcome'] in ('success', 'duplicate') and category != 'none'):
        raise InvalidTelemetry('invalid_severity')
    if record['outcome'] in ('failure', 'rejected', 'retry', 'incomplete') and category == 'none':
        raise InvalidTelemetry('missing_error_category')
    if record['event'] == 'service.error' and record['outcome'] != 'failure':
        raise InvalidTelemetry('invalid_error_event')
    for key in record.keys() & ATTRIBUTES:
        value = record[key]
        if key.endswith('_ref'):
            if type(value) is not str or not re.fullmatch('[a-f0-9]{64}', value):
                raise InvalidTelemetry('invalid_reference')
        elif key == 'event_id':
            identifier(value)
        elif key == 'http_status':
            if type(value) is not int or not 100 <= value <= 599:
                raise InvalidTelemetry('invalid_http_status')
        elif type(value) is not int or not 0 <= value <= 1000 or (key == 'attempt' and value == 0):
            raise InvalidTelemetry('invalid_count')
    if ('photo_ref' in record) != ('session_ref' in record):
        raise InvalidTelemetry('incomplete_binding')
    if len(json.dumps(record, separators=(',', ':'), allow_nan=False).encode('utf-8')) > MAX_LINE:
        raise InvalidTelemetry('signal_too_large')
    return record


def _unique(pairs):
    data = dict(pairs)
    if len(data) != len(pairs):
        raise InvalidTelemetry('duplicate_json_field')
    return data


def parse_json(raw, *, limit=MAX_LINE):
    if type(raw) is bytes:
        if len(raw) > limit:
            raise InvalidTelemetry('input_too_large')
        try:
            raw = raw.decode('utf-8')
        except UnicodeError:
            raise InvalidTelemetry('invalid_json') from None
    try:
        if type(raw) is not str or len(raw) > limit or len(raw.encode('utf-8')) > limit:
            raise InvalidTelemetry('input_too_large')
        return json.loads(raw, object_pairs_hook=_unique, parse_constant=lambda _: (_ for _ in ()).throw(ValueError()))
    except (ValueError, RecursionError, UnicodeError):
        raise InvalidTelemetry('invalid_json') from None


def decode(raw):
    return validate(parse_json(raw))
