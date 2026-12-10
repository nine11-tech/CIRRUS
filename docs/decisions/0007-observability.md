# ADR 0007 — Shared synthetic observability and executable correlation checks

Status: implemented and locally tested; live backend/alert delivery integration
is not attested. Task S03-14, issue #51, R3 mizolah123, support R5.

At baseline b3c202e, HTTP and Kafka correlation contracts exist, Auth and Students
have HTTP adapters, Recognition has an asynchronous worker, and Notifications has
a local receipt/outbox adapter. Attendance has SQL, contracts and acceptance
adapters but no application runtime on this branch. No Prometheus/OpenTelemetry
instrumentation, collector or alert evaluator is configured. Unmerged S03-01 and
S03-07 are not dependencies of this implementation.

Use a dependency-free shared library under services/observability, without adding
a sixth service or expanding the designated host's deployment budget. Emit a
closed JSON schema, finite-label Prometheus counters/histograms, W3C-compatible
context and OTLP/JSON span bodies. Add a bounded central collector and actual alert
evaluation. Existing locked jsonschema tooling still validates the unchanged
HTTP/Kafka contracts; no new Python dependency, runtime image or lock is required.

Instrument executable boundaries through an optional injected Telemetry instance.
Enable stdout telemetry explicitly for the existing Auth/Notifications CLIs using
synthetic environment settings; owner-created Students/Recognition adapters use
the same injected component. Keep all authorization, SQL transactions, business
event bytes and retry/offset decisions with their existing owner. Telemetry sink
failure increments a bounded drop counter and cannot roll back a committed domain
mutation. A bounded QueueSink is available for potentially blocking downstream
collection; synchronous JSON stdout remains an explicit local wiring option.

Preserve correlation_id in the Kafka envelope and event_id as independent delivery
identity. Optional traceparent travels in HTTP/broker headers, not new required
Kafka properties. Header-capable producers preserve parent spans; older three-tuple
publishers use an explicitly unparented correlation-hash fallback. Never invent
causal parentage or trust telemetry as an IAM boundary. Keystone remains the sole
identity/authorization owner. Local diagnostic metrics bind only to loopback.

Prove the acceptance criteria using actual reusable telemetry components over an
explicit synthetic adapter workflow. Reuse LocalSwiftAdapter, FakeBroker,
RecognitionWorker and S01-02 AttendanceAdapter; fixed recognition/review fixtures
stand in for model inference and a human. Only emit reviewed/finalized observations
after the preserved adapter's permission/completeness checks succeed. This is not
a deployed photo-to-attendance backend. Real HTTP loopback and temporary PostgreSQL
tests additionally check instrumentation against executable adapters.

Do not add a database migration: observability owns no attendance state and needs
no cross-service SQL. Central collection, replay deduplication and alert state are
bounded/process-local. Production persistence, log/audit retention policy, replica
aggregation, authenticated TLS collection, network exporters and notification
delivery require deployment decisions and verification on the designated host.
No durable/exactly-once observability or external alert delivery is claimed.

See the [contract](../../contracts/observability-v1.md),
[runbook](../operations/observability.md) and
[execution evidence](../evidence/sprint-3/S03-14.md).
