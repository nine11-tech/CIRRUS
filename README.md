# CIRRUS
Cloud Intelligence & Recognition for Reliable University Systems.
University cloud engineering project for five students across four Agile sprints.
Target: classroom photo → Swift → Kafka/recognition → official-roster reconciliation → human-reviewed P/A export.

IMPLEMENTED: portable foundation bootstrap, capability report, validation, tests and CI definition.
SCAFFOLDED: five service boundaries, web client and infrastructure ownership documentation.
PLANNED: application, local cloud provisioning, containers, CI/CD deployment and observability.
NOT VERIFIED: DevStack/Kubernetes, model inference, full flow, multi-architecture parity and five-person reproduction.

Mandatory stack: local OpenStack DevStack (Keystone, Nova, Neutron, Glance, Swift, Heat), PostgreSQL,
Kafka, Docker, Kubernetes, Terraform, Hugging Face facial recognition, REST APIs and web UI.
Every teammate uses their OWN LOCAL DevStack. No central development cloud. Never commit student photos or embeddings.

Start in a Linux environment with Python 3.12+, Bash, Git and GNU Make:
```sh
make preflight
make setup
make validate
make test
```
No full infrastructure is installed. Work on issue-linked branches, validate locally and request peer review.
Use make clean for Python cache cleanup. Dependency locks and immutable cloud/model versions must precede implementation.

Repository: apps/web contains the future client; services contains auth, students, recognition, attendance and notifications;
infrastructure contains devstack, terraform, heat, kubernetes and docker boundaries; scripts contains bootstrap/checks;
tests contains executable foundation tests plus future integration/e2e boundaries; docs contains source, decisions,
architecture, security, development, operations and sprints; .github contains CI and contribution templates.

Read the [official brief](docs/source/requirements.txt), [traceability](docs/source/traceability.md),
[preserved roadmap](roadmap.html), [backlog procedure](docs/sprints/README.md),
[architecture](docs/architecture/overview.md), [foundation ADR](docs/decisions/0001-foundation.md),
[local cloud ADR](docs/decisions/0002-local-cloud.md), [setup guide](docs/development/getting-started.md),
[privacy requirements](docs/security/privacy.md), [reproduction gate](docs/operations/reproduction.md),
[contribution rules](CONTRIBUTING.md) and [agent instructions](AGENTS.md).
Roadmap approval, roles and GitHub issue publication remain pending. Initialization does not complete Sprint 1.
