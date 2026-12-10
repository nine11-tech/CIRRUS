# Architecture target — PLANNED

S03-14 adds a [shared observability library and executable synthetic proof](../operations/observability.md)
for the adapters available on this branch: structured JSON, finite-label metrics,
correlation/W3C context, bounded collection and evaluated alerts. It is not a sixth
service or a claim of the deployed pipeline below. See
[ADR 0007](../decisions/0007-observability.md) and
[actual evidence](../evidence/sprint-3/S03-14.md).
Teacher web upload → authorized API → private Swift object → Kafka processing request → recognition worker
→ recognition result → attendance reconciliation against official roster in PostgreSQL → human review → final P/A export.
REST provides synchronous operations; Kafka carries object references and correlation IDs, never biometrics.

| Boundary | Ownership |
| --- | --- |
| auth | Keystone integration, scoped sessions and role enforcement |
| students | Students, enrollment, official roster snapshots, Swift reference metadata |
| recognition | Hugging Face model inference, confidence and unknown/duplicate results |
| attendance | Session state, review, reconciliation, P/A finalization and audit |
| notifications | Consume approved attendance events and deliver notifications |

PostgreSQL stores structured records, audit and object IDs; photos remain in Swift. Separate service schemas/roles;
no cross-service writes. Transactional outbox/idempotency, retries and dead-letter behavior require explicit contracts.
The [S01-08 draft contracts](../../contracts/README.md) now specify these boundaries,
five OpenAPI documents and versioned event/DLQ schemas with offline examples.
R1/R4/R5 confirmation is pending; no service or outbox implementation is implied.

S01-09 provides the [PostgreSQL ERD and local schema constraints](postgresql-schema.md)
with [isolated migration and test instructions](../operations/postgresql.md).
Production services and role provisioning remain planned.

Keystone supplies IAM; Nova compute, Neutron isolation, Glance images and Heat orchestration form IaaS.
Self-managed PostgreSQL/Kafka/Kubernetes provide a PaaS-like platform; the attendance UI is SaaS functionality.
Docker images run in Kubernetes on local Nova guests. Metrics, centralized sanitized logs, traces and alerts are planned.
Recognition scaling must be driven by measured queue/load signals. Resource sizing and retention require measurements.
The complete DevStack and Nova guest cluster run on the designated powerful PC. Each contributor develops and tests their owned area on their own PC with synthetic fixtures and service adapters. Integration checkpoints occur in Sprints 2 and 3, followed by two clean acceptance deployments in Sprint 4. Replicas demonstrate application recovery within one physical host.

The checked [single-host service-model and workload-placement decision](../decisions/0005-single-host-service-model.md)
defines the three k3s guests, PostgreSQL/Kafka/model placement and the protected RAM budget.
