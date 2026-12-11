"""Bounded central JSON collector, correlation proof and OTLP/JSON span export."""
from collections import OrderedDict
from datetime import datetime, timezone
import threading

from .context import InvalidTelemetry, identifier
from .signals import decode, seconds, validate


STAGES = (
    ('photo.stored', 'attendance'), ('photo.published', 'attendance'),
    ('recognition.processed', 'recognition'), ('recognition.published', 'recognition'),
    ('attendance.reconciled', 'attendance'), ('attendance.reviewed', 'attendance'),
    ('attendance.finalized', 'attendance'),
)


class Collector:
    def __init__(self, capacity=10000):
        if type(capacity) is not int or not 1 <= capacity <= 10000:
            raise InvalidTelemetry('invalid_capacity')
        self.capacity, self.evicted = capacity, 0
        self._records, self._lock = OrderedDict(), threading.Lock()

    def __call__(self, line):
        record = decode(line)
        key = record['signal_id']
        with self._lock:
            if key in self._records:
                if self._records[key] != record:
                    raise InvalidTelemetry('signal_identity_conflict')
                return False
            if len(self._records) == self.capacity:
                self._records.popitem(last=False)
                self.evicted += 1
            self._records[key] = record
        return True

    def records(self):
        with self._lock:
            return [dict(record) for record in self._records.values()]

    def prove(self, correlation_id):
        identifier(correlation_id)
        records = [record for record in self.records() if record['correlation_id'] == correlation_id
                   and 'photo_ref' in record]
        if not records:
            raise InvalidTelemetry('missing_correlation_evidence')
        if (len({r['photo_ref'] for r in records}) != 1 or len({r['session_ref'] for r in records}) != 1
                or len({r['trace_id'] for r in records}) != 1):
            raise InvalidTelemetry('inconsistent_pipeline_binding')
        # Fail rather than join unrelated photos sharing a correlation. Human review
        # references/summary must agree with finalization; no student rows are logged.
        stages = []
        for event, service in STAGES:
            candidates = [r for r in records if r['event'] == event and r['service'] == service and r['outcome'] == 'success']
            if not candidates:
                raise InvalidTelemetry('missing_pipeline_stage')
            stages.append(min(candidates, key=lambda r: seconds(r['timestamp'])))
        times = [seconds(record['timestamp']) for record in stages]
        if times != sorted(times):
            raise InvalidTelemetry('invalid_lifecycle_order')
        result_refs = {r.get('result_ref') for r in stages[2:]}
        if None in result_refs or len(result_refs) != 1:
            raise InvalidTelemetry('inconsistent_result_binding')
        reviewed, finalized = stages[-2:]
        if (not reviewed.get('review_ref') or finalized.get('review_ref') != reviewed['review_ref']
                or not finalized.get('finalization_ref') or not stages[0].get('object_ref')
                or any(reviewed.get(key) != finalized.get(key) for key in ('present_count', 'absent_count'))
                or any(key not in reviewed for key in ('present_count', 'absent_count'))
                or not 1 <= reviewed['present_count'] + reviewed['absent_count'] <= 1000):
            raise InvalidTelemetry('missing_human_review_evidence')
        # Event identity is independently preserved across publication observations.
        if (not stages[1].get('event_id') or not stages[3].get('event_id')
                or stages[1]['event_id'] == stages[3]['event_id']
                or stages[2].get('event_id') != stages[1]['event_id']
                or stages[4].get('event_id') != stages[3]['event_id']):
            raise InvalidTelemetry('inconsistent_event_binding')
        return {'correlation_id': correlation_id, 'trace_id': stages[0]['trace_id'],
                'photo_ref': stages[0]['photo_ref'], 'session_ref': stages[0]['session_ref'],
                'stages': [r['event'] for r in stages], 'present_count': reviewed['present_count'],
                'absent_count': reviewed['absent_count'], 'verified': True}

    def otlp(self):
        """OTLP/HTTP JSON request body, not an exporter/delivery acknowledgement."""
        spans = []
        for record in self.records():
            validate(record)
            if not int(record['trace_flags'], 16) & 1:
                continue
            stamp = datetime.fromisoformat(record['timestamp'].replace('Z', '+00:00'))
            delta = stamp - datetime(1970, 1, 1, tzinfo=timezone.utc)
            end = (delta.days * 86400 + delta.seconds) * 10**9 + delta.microseconds * 1000
            attrs = {key: record[key] for key in ('correlation_id', 'operation', 'outcome', 'error_category')}
            attrs.update({key: value for key, value in record.items() if key.endswith('_ref')})
            span = {'traceId': record['trace_id'], 'spanId': record['span_id'], 'name': record['event'],
                    'kind': 1, 'startTimeUnixNano': str(max(0, end - record['duration_ns'])),
                    'endTimeUnixNano': str(end), 'flags': int(record['trace_flags'], 16),
                    'attributes': [{'key': key, 'value': {'stringValue': value}} for key, value in attrs.items()],
                    'status': {'code': 2 if record['outcome'] == 'failure' else 0}}
            if record['parent_span_id']:
                span['parentSpanId'] = record['parent_span_id']
            spans.append({'resource': {'attributes': [
                {'key': 'service.name', 'value': {'stringValue': record['service']}},
                {'key': 'deployment.environment.name', 'value': {'stringValue': record['environment']}},
            ]}, 'scopeSpans': [{'scope': {'name': 'cirrus.observability', 'version': '1'}, 'spans': [span]}]})
        return {'resourceSpans': spans}
