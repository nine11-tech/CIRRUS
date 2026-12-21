"""Instrumentation emits only the closed schema; sink failure cannot mutate domain state."""
import json
import queue
import sys
import threading
import time
from uuid import uuid4

from .context import Context, InvalidTelemetry, current
from .metrics import Metrics
from .signals import ATTRIBUTES, ENVIRONMENTS, MAX_LINE, labels, validate, utc


class JSONLineSink:
    def __init__(self, stream):
        self.stream, self.lock = stream, threading.Lock()

    def __call__(self, line):
        if type(line) is not str or len(line) > MAX_LINE:
            raise InvalidTelemetry('invalid_signal_size')
        with self.lock:
            self.stream.write(line + '\n')
            self.stream.flush()


class QueueSink:
    """Optional bounded nonblocking adapter for stdout/file/network integration.

    The caller supplies a drop callback (typically Metrics.dropped). No retry or
    durable delivery is claimed. close(timeout) reports whether queued work drained.
    """
    def __init__(self, sink, *, on_drop, capacity=256):
        if type(capacity) is not int or not 1 <= capacity <= 10000:
            raise InvalidTelemetry('invalid_capacity')
        self.sink, self.on_drop = sink, on_drop
        self.queue = queue.Queue(capacity)
        self.stopped, self.lock = threading.Event(), threading.Lock()
        self.closed = False
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()

    def __call__(self, line):
        if type(line) is not str or len(line) > MAX_LINE:
            self._drop('invalid_signal')
            return
        with self.lock:
            if self.closed:
                self._drop('sink_unavailable')
                return
            try:
                self.queue.put_nowait(line)
            except queue.Full:
                self._drop('queue_full')

    def _drop(self, reason):
        try:
            self.on_drop(reason)
        except Exception:
            pass

    def _run(self):
        while not self.stopped.is_set() or not self.queue.empty():
            try:
                line = self.queue.get(timeout=0.05)
            except queue.Empty:
                continue
            try:
                self.sink(line)
            except Exception:
                self._drop('sink_unavailable')
            finally:
                self.queue.task_done()

    def close(self, timeout=1):
        with self.lock:
            self.closed = True
            self.stopped.set()
        self.thread.join(timeout=timeout)
        return not self.thread.is_alive()


class Telemetry:
    def __init__(self, service, *, environment='development', data_mode='synthetic', sink=None,
                 metrics=None, clock=time.time, monotonic=time.monotonic_ns, make_id=lambda: uuid4().hex):
        labels(service, 'http')
        if environment not in ENVIRONMENTS or data_mode != 'synthetic':
            raise InvalidTelemetry('synthetic_telemetry_only')
        self.service, self.environment = service, environment
        self.sink = JSONLineSink(sys.stdout) if sink is None else sink
        self.metrics = Metrics() if metrics is None else metrics
        self.clock, self.monotonic, self.make_id = clock, monotonic, make_id

    def context(self, correlation_id, traceparents=()):
        return Context.receive(correlation_id, traceparents, make_id=self.make_id)

    def record(self, event, operation, outcome, *, context=None, error_category='none',
               duration_ns=0, attributes=None):
        context = context or current()
        if type(context) is not Context:
            raise InvalidTelemetry('missing_context')
        attributes = {} if attributes is None else attributes
        if type(attributes) is not dict or attributes.keys() - ATTRIBUTES:
            raise InvalidTelemetry('invalid_attributes')
        severity = ('ERROR' if outcome == 'failure' else 'WARN' if outcome in ('rejected', 'retry', 'incomplete') else 'INFO')
        record = dict(
            schema_version=1, timestamp=utc(self.clock()), service=self.service, environment=self.environment,
            severity=severity, event=event, correlation_id=context.correlation_id, trace_id=context.trace_id,
            span_id=context.span_id, parent_span_id=context.parent_span_id, trace_flags=context.flags,
            operation=operation, outcome=outcome, error_category=error_category,
            duration_ns=duration_ns, signal_id=self.make_id(), **attributes,
        )
        validate(record)
        self.metrics.observe(self.service, operation, outcome, error_category, duration_ns)
        try:
            self.sink(json.dumps(record, separators=(',', ':'), allow_nan=False))
        except Exception:
            self.metrics.dropped(self.service, 'sink_unavailable')
            return False
        return True

    def safe_record(self, *args, **kwargs):
        """Used by domain adapters; invalid instrumentation is visible as a drop."""
        try:
            return self.record(*args, **kwargs)
        except Exception:
            safe_drop(self, self.service)
            return False


def safe_drop(telemetry, service):
    try:
        telemetry.metrics.dropped(service, 'invalid_signal')
    except Exception:
        pass


def safe_record(telemetry, *args, **kwargs):
    try:
        return telemetry.safe_record(*args, **kwargs)
    except Exception:
        try:
            safe_drop(telemetry, telemetry.service)
        except Exception:
            pass
        return False


def http_outcome(status):
    if status >= 500:
        return 'failure', 'dependency'
    if status >= 400:
        return 'rejected', 'authorization' if status in (401, 403) else 'validation'
    return 'success', 'none'


def http_context(telemetry, headers, correlation):
    if telemetry is None:
        return None
    try:
        # Public HTTP headers and correlation IDs are client controlled. No
        # internal peer authentication is available at this pre-auth boundary.
        return Context(correlation, uuid4().hex, uuid4().hex[:16])
    except Exception:
        safe_drop(telemetry, telemetry.service)
        return None


def begin_http(telemetry, headers, correlation):
    context = http_context(telemetry, headers, correlation)
    try:
        return context, telemetry.monotonic() if telemetry is not None else 0
    except Exception:
        safe_drop(telemetry, telemetry.service)
        return None, 0


def observe_http(telemetry, context, status, started, *, database_error=False):
    if telemetry is None or context is None:
        return
    outcome, category = http_outcome(status)
    if database_error and status >= 500:
        category = 'database'
    try:
        duration = max(0, telemetry.monotonic() - started)
        telemetry.safe_record('http.request', 'http', outcome, context=context,
                              error_category=category, duration_ns=duration,
                              attributes={'http_status': status})
    except Exception:
        safe_drop(telemetry, telemetry.service)
