# CIRRUS
Cloud Intelligence & Recognition for Reliable University Systems.
University cloud engineering project for five students across four Agile sprints.
Target: classroom photo → Swift → Kafka/recognition → official-roster reconciliation → human-reviewed P/A export.

IMPLEMENTED: portable foundation bootstrap, capability report, validation, tests and CI definition.
LOCAL EXPERIMENTS: R4 Sprint 1 synthetic privacy scenarios and pinned CPU model feasibility;
see [recognition experiments](services/recognition/experiments/README.md).
SCAFFOLDED: five service boundaries, web client and infrastructure ownership documentation.
PLANNED: application, local cloud provisioning, containers, CI/CD deployment and observability.
NOT VERIFIED: DevStack/Kubernetes, recognition accuracy, full flow, final-host performance and clean-deployment repeatability.

S03-01 adds a [runnable Attendance service](services/attendance/README.md) with
PostgreSQL review drafts, explicit human P/A decisions, protected CSV export and
a durable attendance.generated outbox. Live identity, Recognition result serving
and Swift upload integration remain dependencies; see its local test evidence.

Mandatory stack: local OpenStack DevStack (Keystone, Nova, Neutron, Glance, Swift, Heat), PostgreSQL,
Kafka, Docker, Kubernetes, Terraform, Hugging Face facial recognition, REST APIs and web UI.
Each teammate develops and tests owned issues independently on their PC. The full system integrates on one designated powerful PC at the Sprint 2 and 3 checkpoints and for the final DevStack deployment. Never commit student photos or embeddings.

Start in a Linux environment with Python 3.12+, Bash, Git and GNU Make:
```sh
python3 -m venv .venv
. .venv/bin/activate
python3 -m pip install --require-hashes -r tests/contracts/requirements.lock
make preflight
make setup
make validate
make test
make ci        # S01-11 gate: locks, lint, secrets, tests (needs Docker for lint)
```
No full infrastructure is installed. Create issue-linked branches from dev, validate locally and request peer review into dev.
S01-08 adds [draft HTTP/Kafka contracts and offline synthetic checks](contracts/README.md);
R1/R4/R5 confirmation remains pending. Validation tools are locked separately from future service runtimes.
Promote validated integration checkpoints to main. See [contribution rules](CONTRIBUTING.md) for the team workflow.
Use make clean for Python cache cleanup. Dependency locks and immutable cloud/model versions must precede implementation.

Repository: apps/web contains the future client; services contains auth, students, recognition, attendance and notifications;
infrastructure contains devstack, terraform, heat, kubernetes and docker boundaries; scripts contains bootstrap/checks;
tests contains executable foundation tests plus future integration/e2e boundaries; docs contains source, decisions,
architecture, security, development, operations and sprints; .github contains CI and contribution templates.

Read the [official brief](docs/source/requirements.txt), [traceability](docs/source/traceability.md),
[canonical roadmap](roadmap.html), [backlog procedure](docs/sprints/README.md),
[architecture](docs/architecture/overview.md), [foundation ADR](docs/decisions/0001-foundation.md),
[local cloud ADR](docs/decisions/0002-local-cloud.md), [setup guide](docs/development/getting-started.md),
[host readiness probe](docs/operations/host-readiness.md),
[privacy requirements](docs/security/privacy.md), [reproduction gate](docs/operations/reproduction.md),
[contribution rules](CONTRIBUTING.md) and [agent instructions](AGENTS.md).
The roadmap assigns R1 Abderrahman, R2 Khalid, R3 Hamza, R4 Anass and R5 Ismail. GitHub issue publication and deployment evidence are tracked separately. Initialization does not complete Sprint 1.
