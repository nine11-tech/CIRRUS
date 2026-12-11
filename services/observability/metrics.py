"""Finite-label counters/histograms with Prometheus text 0.0.4 exposition."""
from collections import Counter
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import threading

from .context import InvalidTelemetry
from .signals import ERRORS, MAX_DURATION_NS, finite, labels, parse_json


BUCKETS = (0.005, 0.025, 0.1, 0.5, 1.0, 5.0, 30.0, float('inf'))


class Metrics:
    """Counts attempts, not unique business events. Reset on process restart.

    No arbitrary label API exists; all dimensions come from fixed enums. Replays
    are 'duplicate', fresh processing retries are separate attempts. IDs never
    become time-series labels or exemplars.
    """
    def __init__(self):
        self._lock = threading.Lock()
        self.operations, self.errors, self.drops = Counter(), Counter(), Counter()
        self.histograms = {}

    def observe(self, service, operation, outcome, error_category, duration_ns):
        labels(service, operation, outcome)
        if type(error_category) is not str or error_category not in ERRORS:
            raise InvalidTelemetry('invalid_error_category')
        if (outcome in ('success', 'duplicate')) != (error_category == 'none'):
            raise InvalidTelemetry('inconsistent_metric_outcome')
        if type(duration_ns) is not int or not 0 <= duration_ns <= MAX_DURATION_NS:
            raise InvalidTelemetry('invalid_duration')
        with self._lock:
            self.operations[service, operation, outcome] += 1
            if error_category != 'none':
                self.errors[service, operation, error_category] += 1
            buckets, total = self.histograms.setdefault((service, operation), ([0] * len(BUCKETS), 0))
            for index, limit in enumerate(BUCKETS):
                if duration_ns / 1e9 <= limit:
                    buckets[index] += 1
            self.histograms[service, operation] = (buckets, total + duration_ns / 1e9)

    def dropped(self, service, reason):
        labels(service, 'http')
        if reason not in ('sink_unavailable', 'queue_full', 'invalid_signal'):
            raise InvalidTelemetry('invalid_drop_reason')
        with self._lock:
            self.drops[service, reason] += 1

    def snapshot(self, at):
        finite(at)
        with self._lock:
            return {'schema_version': 1, 'observed_at': at,
                    'operations': [[*key, count] for key, count in sorted(self.operations.items())],
                    'errors': [[*key, count] for key, count in sorted(self.errors.items())]}

    def render(self):
        with self._lock:
            lines = ['# HELP cirrus_operations_total Processing attempts by fixed service/operation/outcome.',
                     '# TYPE cirrus_operations_total counter']
            for (service, operation, outcome), count in sorted(self.operations.items()):
                lines.append(f'cirrus_operations_total{{service="{service}",operation="{operation}",outcome="{outcome}"}} {count}')
            lines += ['# HELP cirrus_errors_total Categorized errors without exception text.', '# TYPE cirrus_errors_total counter']
            for (service, operation, category), count in sorted(self.errors.items()):
                lines.append(f'cirrus_errors_total{{service="{service}",operation="{operation}",error_category="{category}"}} {count}')
            lines += ['# HELP cirrus_operation_duration_seconds Attempt duration in seconds.',
                      '# TYPE cirrus_operation_duration_seconds histogram']
            for (service, operation), (buckets, total) in sorted(self.histograms.items()):
                dimensions = f'service="{service}",operation="{operation}"'
                for bound, count in zip(BUCKETS, buckets):
                    value = '+Inf' if bound == float('inf') else str(bound)
                    lines.append(f'cirrus_operation_duration_seconds_bucket{{{dimensions},le="{value}"}} {count}')
                lines.append(f'cirrus_operation_duration_seconds_sum{{{dimensions}}} {total:.9f}')
                lines.append(f'cirrus_operation_duration_seconds_count{{{dimensions}}} {buckets[-1]}')
            lines += ['# HELP cirrus_telemetry_dropped_total Signals not collected.', '# TYPE cirrus_telemetry_dropped_total counter']
            for (service, reason), count in sorted(self.drops.items()):
                lines.append(f'cirrus_telemetry_dropped_total{{service="{service}",reason="{reason}"}} {count}')
            return '\n'.join(lines) + '\n'


def read_snapshot(raw):
    data = parse_json(raw, limit=262144)
    if (type(data) is not dict or set(data) != {'schema_version', 'observed_at', 'operations', 'errors'}
            or type(data['schema_version']) is not int or data['schema_version'] != 1):
        raise InvalidTelemetry('invalid_metric_snapshot')
    finite(data['observed_at'])
    for name in ('operations', 'errors'):
        rows = data[name]
        if type(rows) is not list or len(rows) > 1024:
            raise InvalidTelemetry('invalid_metric_snapshot')
        seen = set()
        for row in rows:
            if type(row) is not list or len(row) != 4:
                raise InvalidTelemetry('invalid_metric_labels')
            service, operation, value, count = row
            if name == 'operations':
                labels(service, operation, value)
            else:
                labels(service, operation)
            if name == 'errors' and (type(value) is not str or value not in ERRORS - {'none'}):
                raise InvalidTelemetry('invalid_error_category')
            if type(count) is not int or not 0 <= count <= 2**63 - 1:
                raise InvalidTelemetry('invalid_counter')
            key = service, operation, value
            if key in seen:
                raise InvalidTelemetry('duplicate_metric_series')
            seen.add(key)
    return data


def metrics_server(address, metrics):
    """Separate loopback-only diagnostics listener; no public API/auth changes."""
    if address[0] != '127.0.0.1':
        raise InvalidTelemetry('metrics_requires_loopback')

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_args):
            return

        def do_GET(self):
            if self.path != '/metrics':
                self.send_error(404)
                return
            body = metrics.render().encode('ascii')
            self.send_response(200)
            self.send_header('Content-Type', 'text/plain; version=0.0.4; charset=utf-8')
            self.send_header('Content-Length', str(len(body)))
            self.send_header('Cache-Control', 'no-store')
            self.end_headers()
            self.wfile.write(body)

    return ThreadingHTTPServer(address, Handler)
