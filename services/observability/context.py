"""Bounded correlation and W3C version-00 propagation without domain payloads."""
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from hashlib import sha256
import re
from uuid import uuid4


ID = re.compile(r'[A-Za-z0-9][A-Za-z0-9_-]{0,63}', re.ASCII)
HEX32 = re.compile(r'[0-9a-f]{32}', re.ASCII)
HEX16 = re.compile(r'[0-9a-f]{16}', re.ASCII)
PARENT = re.compile(r'00-([0-9a-f]{32})-([0-9a-f]{16})-([0-9a-f]{2})', re.ASCII)
CURRENT = ContextVar('cirrus_telemetry_context', default=None)


class InvalidTelemetry(ValueError):
    """Fixed diagnostic only: never include the rejected value."""


def identifier(value):
    if type(value) is not str or not ID.fullmatch(value):
        raise InvalidTelemetry('invalid_identifier')
    return value


def hex_id(value, pattern):
    if type(value) is not str or not pattern.fullmatch(value) or int(value, 16) == 0:
        raise InvalidTelemetry('invalid_trace_context')
    return value


def reference(kind, value):
    if kind not in ('photo', 'session', 'object', 'result', 'review', 'finalization'):
        raise InvalidTelemetry('invalid_reference_kind')
    identifier(value)
    return sha256((kind + ':' + value).encode('ascii')).hexdigest()


@dataclass(frozen=True)
class Context:
    correlation_id: str
    trace_id: str
    span_id: str
    parent_span_id: str | None = None
    flags: str = '01'

    def __post_init__(self):
        identifier(self.correlation_id)
        hex_id(self.trace_id, HEX32)
        hex_id(self.span_id, HEX16)
        if self.parent_span_id is not None:
            hex_id(self.parent_span_id, HEX16)
        if type(self.flags) is not str or not re.fullmatch(r'[0-9a-f]{2}', self.flags):
            raise InvalidTelemetry('invalid_trace_context')

    @classmethod
    def receive(cls, correlation_id, traceparents=(), *, make_id=lambda: uuid4().hex):
        """Invalid optional traceparent is ignored; correlation itself is mandatory.

        Without broker headers, a correlation-derived trace ID gives a joinable
        segment with no invented parent. It is a fallback, not a W3C random ID.
        Baggage/tracestate are deliberately neither read nor propagated.
        """
        identifier(correlation_id)
        match = None
        if type(traceparents) in (tuple, list) and len(traceparents) == 1 and type(traceparents[0]) is str:
            match = PARENT.fullmatch(traceparents[0])
        if match and int(match[1], 16) and int(match[2], 16):
            trace, parent, flags = match.groups()
        else:
            trace = sha256(('cirrus-correlation-v1:' + correlation_id).encode('ascii')).hexdigest()[:32]
            parent, flags = None, '01'
        return cls(correlation_id, trace, make_id()[-16:], parent, flags)

    def child(self, *, make_id=lambda: uuid4().hex):
        return Context(self.correlation_id, self.trace_id, make_id()[-16:], self.span_id, self.flags)

    @property
    def traceparent(self):
        return f'00-{self.trace_id}-{self.span_id}-{self.flags}'

    def http_headers(self):
        return {'X-Correlation-ID': self.correlation_id, 'traceparent': self.traceparent}

    def kafka_headers(self):
        return [('traceparent', self.traceparent.encode('ascii'))]


def kafka_context(event, headers=(), *, make_id=lambda: uuid4().hex):
    """Call only after the existing consumer schema/key check has accepted event."""
    identifier(event['event_id'])  # Independent of the correlation, never used as it.
    correlation = identifier(event['correlation_id'])
    parents = []
    if type(headers) in (tuple, list) and len(headers) <= 16:
        for header in headers:
            if type(header) not in (tuple, list) or len(header) != 2:
                continue
            key, value = header
            if key == 'traceparent':
                if type(value) is bytes and len(value) <= 55:
                    try:
                        parents.append(value.decode('ascii'))
                    except UnicodeError:
                        parents.append('invalid')
                else:
                    parents.append('invalid')
    return Context.receive(correlation, parents, make_id=make_id)


def carrier_headers(message):
    """An unavailable optional telemetry carrier must not fail business handling."""
    try:
        headers = getattr(message, 'headers', None)
        return headers() if callable(headers) else ()
    except Exception:
        return ()


@contextmanager
def bind(context):
    mark = CURRENT.set(context)
    try:
        yield context
    finally:
        CURRENT.reset(mark)


def current():
    return CURRENT.get()
