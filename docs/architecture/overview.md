# Architecture target — PLANNED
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
no cross-service writes. Transactional outbox/idempotency, retries and dead-letter behavior need contracts in S01-08.
Keystone supplies IAM; Nova compute, Neutron isolation, Glance images and Heat orchestration form IaaS.
Self-managed PostgreSQL/Kafka/Kubernetes provide a PaaS-like platform; the attendance UI is SaaS functionality.
Docker images run in Kubernetes on local Nova guests. Metrics, centralized sanitized logs, traces and alerts are planned.
Recognition scaling must be driven by measured queue/load signals. Resource sizing and retention require measurements.
