# S03-14 telemetry contract v1

This is a shared internal observability boundary, not a sixth service, public API,
Kafka business event or authorization source. Published HTTP/Kafka schemas remain
unchanged. The code authority is services/observability/signals.py.

Each newline-delimited JSON signal contains schema_version=1, timestamp, service,
environment, severity, event, operation, outcome, error_category, correlation_id,
trace_id, span_id, parent_span_id, trace_flags, duration_ns and signal_id.
UTC timestamps end in Z. Services are auth, students, recognition, attendance and
notifications; environments are development, test and integration. Real-data mode
is not supported. Fields, events, outcomes, operations and categories are closed.

Signals are at most 4096 UTF-8 bytes. Correlation/event/signal IDs use the existing
1..64 ASCII alphanumeric/underscore/hyphen contract. Trace/span IDs are nonzero
lowercase 32/16-digit hex; parent is nullable. Duration is an integer from zero
through one day in nanoseconds. Counts/attempts are bounded by 1000; attempts
start at one. Duplicate JSON keys, NaN, unrecognized fields and malformed times
are rejected with fixed diagnostics that exclude rejected values.

Optional fields are photo_ref, session_ref, object_ref, result_ref, review_ref,
finalization_ref, event_id, http_status, attempt, present_count and absent_count.
Reference fields are domain-separated SHA-256 digests of validated opaque IDs,
not photo contents/ETags. Photo/session references must occur together. These are
pseudonymous linkage metadata, not proof of anonymity. No student IDs, names,
decisions per student, full rosters, byte contents, embeddings, URLs, credentials,
exception text or arbitrary attributes are accepted.

| Outcome | Severity | Category |
| --- | --- | --- |
| success / duplicate | INFO | none |
| rejected / retry / incomplete | WARN | fixed non-none category |
| failure | ERROR | fixed non-none category |

Categories: validation, authorization, dependency, database, processing, delivery
and unexpected. No exception repr/body is used. service.error requires failure.
HTTP instrumentation logs an attempted response, not confirmed client delivery.
Recognition processing and confirmed result publication are separate observations.

## Propagation

An ingress caller supplies the required X-Correlation-ID. Existing Auth/Students
adapters still reject missing, duplicate or invalid values with HTTP 400 and a
fresh safe response correlation. Never repair an invalid value into trusted input.
New pipeline work uses a new opaque correlation; retries, related events and
review/finalization keep the original upload correlation. An independent GET can
use its own request correlation while its resource body retains the upload's ID.

Public HTTP boundaries create a fresh random trace and ignore inbound traceparent,
including for authenticated clients: no trusted internal-peer transport is defined
at that boundary. Correlation IDs remain independent. Kafka transport context is
accepted only from the configured trusted broker/producer boundary; optional W3C
version-00 traceparent is validated; malformed/duplicate/all-zero
values are ignored and start a safe segment. ContextVars isolate request-local
context. Outbound HTTP headers carry correlation and traceparent, never arbitrary
baggage/tracestate. Kafka correlation stays in the unchanged envelope; traceparent
uses optional broker record headers. kafka_context is called only after the
existing consumer schema/key check. Event identity remains independent of
correlation and is never overwritten to create a trace.

Recognition uses optional broker.publish_with_headers(records, headers) if an
instrumented transport implements it; otherwise the original three-tuple publish
API remains compatible. Both paths publish identical business key/value bytes and
retain publish-before-offset-commit behavior. Without headers, a stable hash of
the correlation creates a joinable trace segment with no invented parent. This
fallback is not a random globally unique trace ID or a claim of full W3C causal
parentage. Production producers/outboxes must carry supported headers explicitly
for full parent continuity. Notifications' existing outbox retains correlation
in its envelope; no outbox/schema rewrite is introduced.

## Metrics and collection

Prometheus text 0.0.4 exports cirrus_operations_total(service,operation,outcome),
cirrus_errors_total(service,operation,error_category),
cirrus_operation_duration_seconds(service,operation) cumulative buckets/sum/count,
and cirrus_telemetry_dropped_total(service,reason). Operations are service-scoped
fixed enums. No correlation, trace, photo, session, student or event labels exist.
Counters count attempts: retry/duplicate processing is not a unique business
event. They reset on restart; they do not establish exactly-once delivery.

An offline metric snapshot contains schema_version, observed_at, operations and
errors arrays of validated finite-label counter rows. The parser rejects extra
labels/fields, duplicates, negative/noninteger counts and oversized input. It is
the executable alert check's replay format, not a Prometheus remote-write format.

The central collector ingests protected JSONL streams, validates each record,
deduplicates signal_id within its bounded retained window and reports evictions.
Conflicting reuse fails. Metric snapshots are snapshots, not additive deliveries;
replay must not add them together. OTLP/HTTP JSON span bodies can be exported with
service.name, deployment.environment.name and the fixed safe attributes; sampled=0
records are retained as logs and excluded from span export. No network exporter,
delivery acknowledgement, persistent backend or cryptographic provenance is implied.

## Correlation and alerts

The proof requires photo.stored, photo.published, recognition.processed,
recognition.published, attendance.reconciled, attendance.reviewed and
attendance.finalized success observations in logical timestamp order. It checks
the expected service, one photo/session/trace, consistent result/review references,
independent producer/consumer event association and a nonempty reviewed aggregate
P/A count. Missing/mismatched evidence fails; multiple photos sharing a correlation
are ambiguous and require separate pipeline correlations under this proof profile.
This checks telemetry evidence, not authenticity or authorization of domain data.

OperationFailure fires critical only when a recent ERROR/failure signal agrees
with a positive increase/reset of the corresponding failure counter and a nonzero
categorized error counter. A stable service/operation fingerprint deduplicates
retries while active. A later successful attempt resolves it; expiry of a quiet
lookback window resolves it with a distinct reason, not a claim of business health.
Stale/future metric snapshots or regressing evaluation clocks fail closed.
Evaluator state is local to its lifetime; external durable deduplication and alert
delivery remain deployment integration work.
