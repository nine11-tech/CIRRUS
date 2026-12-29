"""Deterministic local alert evaluation over actual JSON signals and counter snapshots."""
from hashlib import sha256
import json

from .context import InvalidTelemetry
from .metrics import read_snapshot
from .signals import finite, seconds, validate, utc


class AlertEvaluator:
    """One incident per service/operation, not per event/correlation or retry.

    Fire only on a new failure counter and a recent corresponding ERROR signal.
    Keep active until a later successful attempt or a quiet lookback window.
    State is process-local; external persistence/delivery are deployment work.
    """
    def __init__(self, *, window_seconds=60):
        if type(window_seconds) is not int or not 1 <= window_seconds <= 3600:
            raise InvalidTelemetry('invalid_alert_window')
        self.window = window_seconds
        self.active, self.previous, self.previous_errors = {}, {}, {}
        self.last_at = None

    def evaluate(self, metrics, records, *, now):
        finite(now)
        snapshot = read_snapshot(json.dumps(metrics, allow_nan=False))
        if (self.last_at is not None and now < self.last_at) or not 0 <= now - snapshot['observed_at'] <= self.window:
            raise InvalidTelemetry('stale_metric_snapshot')
        if type(records) is not list or len(records) > 10000:
            raise InvalidTelemetry('invalid_signal_batch')
        for record in records:
            validate(record)
        counters = {(service, operation, outcome): count for service, operation, outcome, count in snapshot['operations']}
        errors = {(service, operation, category): count for service, operation, category, count in snapshot['errors']}
        recent = [r for r in records if 0 <= now - seconds(r['timestamp']) <= self.window]
        changes = []
        keys = set(self.active) | {(r['service'], r['operation']) for r in recent if r['outcome'] == 'failure'}
        for key in sorted(keys):
            failed = [r for r in recent if (r['service'], r['operation']) == key and r['outcome'] == 'failure']
            healthy = [r for r in recent if (r['service'], r['operation']) == key and r['outcome'] == 'success']
            latest = max(failed, key=lambda r: seconds(r['timestamp']), default=None)
            recovery = max(healthy, key=lambda r: seconds(r['timestamp']), default=None)
            count = counters.get((*key, 'failure'), 0)
            previous = self.previous.get(key, 0)
            increase = count - previous if count >= previous else count  # Process restart/reset.
            recovered = recovery is not None and (latest is None or seconds(recovery['timestamp']) > seconds(latest['timestamp']))
            if key in self.active and (recovered or latest is None):
                incident = dict(self.active.pop(key), state='resolved', updated_at=utc(now),
                                reason='healthy_attempt' if recovered else 'quiet_window')
                changes.append(incident)
            elif key not in self.active and latest is not None and not recovered and increase > 0:
                error_key = (*key, latest['error_category'])
                error_count = errors.get(error_key, 0)
                old_error = self.previous_errors.get(error_key, 0)
                if (error_count - old_error if error_count >= old_error else error_count) <= 0:
                    self.previous[key] = count
                    continue
                incident = {'rule': 'OperationFailure', 'state': 'firing', 'severity': 'critical',
                            'service': key[0], 'operation': key[1], 'error_category': latest['error_category'],
                            'correlation_id': latest['correlation_id'], 'fired_at': utc(now), 'updated_at': utc(now),
                            'reason': 'error_log_and_metric',
                            'fingerprint': sha256(('|'.join(key) + '|OperationFailure').encode()).hexdigest()}
                self.active[key] = incident
                changes.append(dict(incident))
            self.previous[key] = count
        self.previous_errors = errors
        self.last_at = now
        return changes
