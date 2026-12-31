# CIRRUS

**Cloud services architecture · Group 5 · December 31, 2026**

## An attendance sheet checked by the teacher

CIRRUS helps a teacher prepare the attendance sheet from a photo of the class. The teacher chooses a module and a session, sends the photo, checks the results, then exports one decision per student: **P** (present) or **A** (absent). The official roster stays the reference. A face that is missing or detected twice decides nothing: the teacher always makes the decision.

**Status on December 31, 2026: local demonstration with synthetic data.** The demonstration runs in the browser, with fictional students and scripted responses. It produces six rows in the official order: four present and two absent. Three limits must be known from the start:

- **Recognition does not identify the students yet.** The service finds faces, but it reports them all as “unknown”. The names visible in the demonstration are scripted.
- **The deployment of the application on DevStack is not proven.**
- **PostgreSQL has no TLS in the current version.** Kafka is configured with TLS.

[Capture export : Final export of the synthetic demonstration]

### The team

| Member | Responsibility |
|---|---|
| R1 · Abderrahman Chaoui | Product, teacher interface, coordination and acceptance |
| R2 · Khalid | DevStack, OpenStack, Terraform and infrastructure evidence |
| R3 · Hamza | Backend, PostgreSQL and attendance records |
| R4 · Anass | Recognition, evaluation and protection of biometric data |
| R5 · Ismail | Platform, Kafka, automation and quality checks |

<strong style="color:#c00000">TO COMPLETE</strong>: full names of the five members, as on the group’s registration sheet.

Details: [work packages](https://github.com/nine11-tech/CIRRUS/tree/9e62226b60dd0e12e006290cf1b05f7e49616ccd/docs/sprints/S01-01-scope-and-work-packages.md), [registration of group 5](https://github.com/nine11-tech/CIRRUS/tree/9e62226b60dd0e12e006290cf1b05f7e49616ccd/docs/sprints/S01-15-registration-and-calendar.md).

---

## 1. The workflow, from photo to CSV

### The planned workflow

1. The teacher signs in and opens an authorized session. The Attendance service attaches a frozen copy of the official roster to this session.
2. The teacher sends the photo. Attendance puts it in a private Swift container and records only its reference in PostgreSQL.
3. The Kafka event `photo.stored` informs the Recognition service. It contains the reference of the photo, never the image.
4. Recognition reads the photo from Swift, runs the model, records the result and publishes `recognition.completed`.
5. Attendance reads this result over REST and reconciles it with the session.
6. The teacher handles each flag, then confirms a P or A decision for each student.
7. Finalization allows the CSV export and produces the event `attendance.generated` for Notifications.

![Target flow of the five services](figures/flux-fr.svg)

*Design diagram. It shows the target, not an observed deployment. The reading of the result over REST and the event `recognition.completed` are not drawn.*

### Where the implementation stops

- **No identification.** The [recognition service](https://github.com/nine11-tech/CIRRUS/tree/9e62226b60dd0e12e006290cf1b05f7e49616ccd/services/recognition/runtime.py) uses the models [YuNet and SFace](https://github.com/nine11-tech/CIRRUS/tree/9e62226b60dd0e12e006290cf1b05f7e49616ccd/services/recognition/experiments/models.lock.json), taken from Hugging Face. Their size and checksum are verified at startup. But the service has no comparison with the enrolled students: it records unknown faces.
- **No reading by event in Attendance.** Attendance does not consume `recognition.completed` yet ([issue 188](https://github.com/nine11-tech/CIRRUS/issues/188)). It reads the result over REST.
- **What the CSV proves.** A correct CSV proves that the review and the export work. It proves nothing about recognition.

### The five services

| Service | Role |
|---|---|
| Auth | Checks the identity and the rights with Keystone. There is no second directory. |
| Students | Provides the students, the modules and the official roster. |
| Attendance | Manages the session, the photo, the human review, the finalization and the export. |
| Recognition | Reads the authorized photo, analyzes it and exposes the result through a protected API. |
| Notifications | Processes the final event and avoids duplicate sending. |

Each service writes only to its own data. Exchanges go through [REST contracts](https://github.com/nine11-tech/CIRRUS/tree/9e62226b60dd0e12e006290cf1b05f7e49616ccd/contracts/http/v1) and a [catalog of Kafka events](https://github.com/nine11-tech/CIRRUS/tree/9e62226b60dd0e12e006290cf1b05f7e49616ccd/infrastructure/kafka/topics.json).

## 2. The cloud choices and their justification

The distribution comes from [architecture decision 0005](https://github.com/nine11-tech/CIRRUS/tree/9e62226b60dd0e12e006290cf1b05f7e49616ccd/docs/decisions/0005-single-host-service-model.md) and the [plan of the machine](https://github.com/nine11-tech/CIRRUS/tree/9e62226b60dd0e12e006290cf1b05f7e49616ccd/infrastructure/architecture/single-host-plan.json). This plan is accepted, but it is not deployed yet.

### IaaS: the OpenStack infrastructure

| Component | Why this choice |
|---|---|
| Keystone | A single source for users, roles and projects. We avoid a second identity system. |
| Nova | Three virtual machines separate the control plane, the general services and recognition. |
| Neutron | Private networks and security groups to limit access. |
| Glance | A common and controlled Ubuntu image for the machines. |
| Swift | Storage of the photos, which are large, outside the database, with private access and expiry. |
| Heat | Description of all the virtual machines in a single template. |

Terraform is not a service for the user: it is the tool that describes and creates this infrastructure. Each resource has a single owner: Terraform manages the networks, the security groups, the Swift containers and the call to Heat. Heat manages the machines. Kubernetes manages the applications.

### PaaS: a platform managed by the team

| Component | Why this choice |
|---|---|
| Docker and Kubernetes (k3s) | Versions pinned in images. Kubernetes places the containers and restarts those that fail. k3s is suitable for a small machine. |
| Helm | Describes a complete version of the application. |
| PostgreSQL | Transactions, uniqueness and history for structured data. |
| Kafka | Separates the sending of the photo from its processing, and absorbs peaks. |
| KEDA | Adds or removes recognition instances according to the lag in Kafka, from one to three. |
| Traefik | HTTPS entry point and distribution of requests. |
| Observability | Logs, metrics, traces and alerts in the same place. |

We speak of a “PaaS-like” platform: it provides the same services, but the team installs and maintains it. It is not a PaaS managed by a provider.

### SaaS: the application for the teacher

The web interface and the five services form the SaaS part. The teacher uses a browser and receives a CSV, without managing any infrastructure. This is the intended model: we do not claim that a service is hosted and available today.

### Sizing and costs

Everything must fit on a single PC with 64 GiB, in a virtual machine with 34 GiB and 12 virtual processors.

| Element | Memory | Virtual processors |
|---|---|---|
| k3s control machine | 4 GiB | 2 |
| Machine for the general services, PostgreSQL and Kafka | 6 GiB | 2 |
| Recognition machine | 8 GiB | 4 |
| DevStack and system | 9 GiB | 4 |
| Protected reserve | 5 GiB | – |

The plan uses 27 GiB and keeps a margin of 18.71% ([coordination of the PC](https://github.com/nine11-tech/CIRRUS/tree/9e62226b60dd0e12e006290cf1b05f7e49616ccd/docs/sprints/S01-18-integration-coordination.md)). To save memory, the planned version keeps a single PostgreSQL instance and a single Kafka broker. A short retention period in Swift also reduces storage. The real costs, the memory peaks and the recovery times on this PC have not been measured.

**Two deliberate choices.** We preferred a floating IP with Traefik to Octavia. The Octavia machines do not fit in the memory plan and bring no resilience on a single PC ([decision and tests](https://github.com/nine11-tech/CIRRUS/tree/9e62226b60dd0e12e006290cf1b05f7e49616ccd/docs/evidence/sprint-3/S03-18.md)). And because everything relies on a single PC, a failure of this PC stops everything: this project cannot demonstrate hardware high availability ([decision 0002](https://github.com/nine11-tech/CIRRUS/tree/9e62226b60dd0e12e006290cf1b05f7e49616ccd/docs/decisions/0002-local-cloud.md)).

## 3. The PostgreSQL schema

Each service owns its schema. There are no foreign keys and no direct writes between services. The full schema is in the [technical documentation](https://github.com/nine11-tech/CIRRUS/tree/9e62226b60dd0e12e006290cf1b05f7e49616ccd/docs/architecture/postgresql-schema.md) and in the [SQL migrations](https://github.com/nine11-tech/CIRRUS/tree/9e62226b60dd0e12e006290cf1b05f7e49616ccd/database/migrations).

![Main tables of the students and attendance schemas](figures/schema-fr.svg)

*Main tables only. The official roster goes from students to attendance over REST, without an SQL link. The recognition and notifications schemas are not drawn.*

| Schema | Content |
|---|---|
| students | Students, modules, enrollments, versioned official rosters and Swift references of the reference photos. |
| attendance | Frozen copy of the roster, sessions, photo references, flags, reviews, decisions, finalization and audit. |
| recognition | Jobs and detailed results of the analysis. |
| notifications | Events received and sent, to avoid duplicates. |

### The rules that the database protects

- **No photo in PostgreSQL.** There is no column for the bytes of an image. The database keeps the container, the identifier of the object and its checksum.
- **The official order is kept.** Each row has a position. The CSV follows this position, not the order of the faces.
- **Never an automatic absence.** A proposal is P or stays empty. An A needs a human decision with a reason.
- **Only one finalization per session.** A result that arrives after the finalization is refused.
- **A trace of each decision.** The register keeps who decided, when and why.

A concurrency error was found during the tests: a late result could pass with an old view of the data. The fix forces the transactions to meet on the row of the session. Tests with real concurrent transactions cover it ([explanation](https://github.com/nine11-tech/CIRRUS/tree/9e62226b60dd0e12e006290cf1b05f7e49616ccd/docs/architecture/postgresql-schema.md)).

## 4. Security and GDPR

| Topic | What exists | What is missing |
|---|---|---|
| Access | Rights per module, checked with Keystone on each request. Separate accounts for the teacher, the roster administrator and the services ([decision 0008](https://github.com/nine11-tech/CIRRUS/tree/9e62226b60dd0e12e006290cf1b05f7e49616ccd/docs/decisions/0008-access-rights.md)). | The effective rights, the refusal between projects and the revocation have not been verified on the deployed application. Decision 0008 is still waiting for a review. |
| Recognition results | Reading limited to the teachers of the module. | A teacher can read the results of a colleague in the same module. The limit to the owner of the session remains to be done ([issue 198](https://github.com/nine11-tech/CIRRUS/issues/198)). |
| Transport | Kafka is configured with TLS. The gateway was tested with its certificate. | **PostgreSQL has no TLS in the current version.** The refusal of plaintext traffic by the gateway, the database and Kafka is not proven on DevStack. |
| Storage | The encryption of Swift and of a PostgreSQL disk was tested separately ([test](https://github.com/nine11-tech/CIRRUS/tree/9e62226b60dd0e12e006290cf1b05f7e49616ccd/docs/evidence/sprint-3/S03-16.md)). | No evidence of data that is encrypted, then read again by an authorized account, on the real system. |
| Secrets | Secrets kept outside Git, with an automatic check of the repository. | The backup copy of the lab’s certificate authority has not been verified. |

### Biometric data

A class photo and a face embedding are very sensitive data. Our rules are in the [privacy document](https://github.com/nine11-tech/CIRRUS/tree/9e62226b60dd0e12e006290cf1b05f7e49616ccd/docs/security/privacy.md) and the [threat model](https://github.com/nine11-tech/CIRRUS/tree/9e62226b60dd0e12e006290cf1b05f7e49616ccd/docs/security/threat-model.md):

- **Synthetic data only.** No real student, no real class photo.
- **Minimization.** No image and no face embedding in Kafka or in the logs.
- **Human decision.** The machine proposes, the teacher decides.
- **Limited retention.** Swift deletes the object on a set date. The database is cleaned only after it is observed that the object is gone ([28 tests](https://github.com/nine11-tech/CIRRUS/tree/9e62226b60dd0e12e006290cf1b05f7e49616ccd/docs/evidence/sprint-3/S03-07.md)). This does not prove physical erasure or the erasure of backups.

**We do not claim that CIRRUS complies with the GDPR.** Before any real photo, the following are missing: the agreement of the institution, a legal basis or explicit consent, the name of the data controller, the retention periods, the exercise of the rights of access and erasure, the study of whether an impact assessment is needed, and a roll call solution without biometrics. As long as these points are missing, the use of real data stays blocked.

---

## 5. The demonstration

The demonstration follows a fictional session with six students. The scenario deliberately contains a face detected twice, an unknown face, an ambiguous case and a student who is not detected.

[Capture finalisation : Total before the finalization in the synthetic demonstration]

| Official order | 1 | 2 | 3 | 4 | 5 | 6 |
|---|---|---|---|---|---|---|
| Fictional student | SYN-003 | SYN-001 | SYN-006 | SYN-002 | SYN-005 | SYN-004 |
| Decision | P | P | A | P | P | A |

The workflow also shows the refusals. An invalid file is rejected. An incomplete review blocks the finalization, and the export is impossible before the validation. The decisions of the scenario are in the [reference file](https://github.com/nine11-tech/CIRRUS/tree/9e62226b60dd0e12e006290cf1b05f7e49616ccd/tests/fixtures/attendance/review-decisions.json).

The full instructions are in the document **TEACHER-GUIDE.pdf**. The gallery **UI/index.html** shows all the steps in pictures, without a connection to the cloud. The interface is in English.

---

## 6. Results

We separate three levels of proof. A result at one level never proves the next level.

### Group 1: proven locally

*On our computers or GitHub machines, with synthetic data. The first five rows are about [PR 218](https://github.com/nine11-tech/CIRRUS/pull/218), which contains the new interface. The tests are for its commit `7923f8311efc423f0fc795547adf73977abac6d3`; the screenshots and CSV files come from `3deb333`, with the same interface code. [Anass](https://github.com/nine11-tech/CIRRUS/pull/218#pullrequestreview-6573994386) and [Ismail](https://github.com/nine11-tech/CIRRUS/pull/218#pullrequestreview-6569047495) reviewed this commit with comments. It is a draft, not approved and not merged. The Sprint 4 merges are frozen by the [decision of December 30](https://github.com/nine11-tech/CIRRUS/issues/61#issuecomment-8237541636).*

| Check | Result |
|---|---|
| Web code | 193 unit tests passed. Type check passed. |
| Workflow in the browser | 56 tests passed with simulated responses, including the refused early export and the retries. |
| Acceptance tool | 56 tests passed, none skipped. They check the tool, not the cloud. |
| Screenshots | 11 scenarios and 122 images: light and dark themes, three screen sizes. |
| CSV export | Six files of 235 bytes, identical to the [expected CSV](https://github.com/nine11-tech/CIRRUS/tree/9e62226b60dd0e12e006290cf1b05f7e49616ccd/tests/fixtures/attendance/expected-reviewed.csv). |
| Three HTTP services together | Students, the reading part of Recognition, and Attendance produce the expected CSV with a real isolated PostgreSQL. Access to Swift, to the identity and to the results goes through test adapters ([partial evidence](https://github.com/nine11-tech/CIRRUS/tree/9e62226b60dd0e12e006290cf1b05f7e49616ccd/docs/evidence/sprint-3/S03-10.md)). |
| Model speed, 2 faces | 8.20 photos per second, 127.8 ms at the 95th percentile: provisional target met ([PR 143, not merged](https://github.com/nine11-tech/CIRRUS/pull/143)). |
| Model speed, 32 faces | 0.93 photos per second, 1166.5 ms at the 95th percentile: **target missed**. The image is an artificial mosaic. |
| Reproducible images | Six images (amd64) rebuilt independently from the published version `4615b4d` give the same digests as the published images. The index of the interface is identical ([comparison](https://github.com/nine11-tech/CIRRUS/issues/61#issuecomment-8201506179)). |

The local continuous integration passed after a rerun with Python 3.12, OpenCV and correct file permissions. The web checks ran on December 31 with npm 12.2.0, which the project pins: on a GitHub machine at `7923f83` ([run](https://github.com/oubellaismail/CIRRUS/actions/runs/52881327364)) and on our computer at `e593a89`, with the same results.

A small [face comparison experiment](https://github.com/nine11-tech/CIRRUS/tree/9e62226b60dd0e12e006290cf1b05f7e49616ccd/docs/evidence/sprint-3/S03-08.md) gave six correct matches and two rejected unknowns, from a single synthetic image. It is a technical test, not an accuracy measurement, and this comparison is not integrated into the service.

### Group 2: proven in an isolated test

*A part of the system, tested alone. Some tests used the real DevStack, but never the complete application.*

| Test | Result | Limit |
|---|---|---|
| [OpenStack services](https://github.com/nine11-tech/CIRRUS/tree/9e62226b60dd0e12e006290cf1b05f7e49616ccd/docs/evidence/sprint-2/S02-17-live-run-2026-12-05.md), DevStack, December 5 | Keystone, Nova, Neutron, Glance, Swift and Heat respond. A small virtual machine started. Anonymous access to Swift refused. | Not a clean reinstallation. |
| [Terraform](https://github.com/nine11-tech/CIRRUS/tree/9e62226b60dd0e12e006290cf1b05f7e49616ccd/docs/evidence/sprint-2/S02-18-live-terraform-2026-12-06.md), DevStack, December 6 | Two private Swift containers created. Second apply: no change. Six network and image resources present. | No machine and no application. |
| [Photo, Swift, Kafka, recognition](https://github.com/nine11-tech/CIRRUS/issues/37#issuecomment-7916655218), DevStack, December 21 | A synthetic image went through the real Keystone and Swift, then through Kafka and the recognition service. Only one event of each type and no message in error. Forbidden access correctly refused. | Kafka and PostgreSQL were temporary. Image without a face, so an “incomplete” result was expected. No Kubernetes, no review and no CSV. |
| [Scaling with the load](https://github.com/nine11-tech/CIRRUS/tree/9e62226b60dd0e12e006290cf1b05f7e49616ccd/docs/evidence/sprint-3/S03-13.md), temporary k3s | Lag of 120 messages: from 1 to 3 instances, then back to 1 after 171 s. | An idle program replaced recognition. |
| [Gateway](https://github.com/nine11-tech/CIRRUS/tree/9e62226b60dd0e12e006290cf1b05f7e49616ccd/docs/evidence/sprint-3/S03-18.md) and [certificate](https://github.com/nine11-tech/CIRRUS/tree/9e62226b60dd0e12e006290cf1b05f7e49616ccd/docs/evidence/sprint-3/S03-17-gateway-certificate.md) | 23 correct routing cases, 200 requests shared 100/100. 28 certificate cases as expected. | Example services, local network. |
| [Kafka TLS](https://github.com/nine11-tech/CIRRUS/tree/9e62226b60dd0e12e006290cf1b05f7e49616ccd/docs/evidence/sprint-3/S03-22-kafka-tls-k3s-2026-12-23.md), temporary k3s | 11 cases out of 11: plaintext traffic and wrong certificate refused. | Not on DevStack. |
| [Encryption at rest](https://github.com/nine11-tech/CIRRUS/tree/9e62226b60dd0e12e006290cf1b05f7e49616ccd/docs/evidence/sprint-3/S03-16.md) | Content encrypted in Swift, no plaintext data on the closed PostgreSQL disk, wrong key refused. | Disposable data and PostgreSQL 16, not version 18.7 of the project. |
| [Recovery of PostgreSQL and Kafka](https://github.com/nine11-tech/CIRRUS/tree/9e62226b60dd0e12e006290cf1b05f7e49616ccd/docs/evidence/sprint-3/S03-23.md) | PostgreSQL recovered in about 0.3 s, by manual promotion. Kafka, with three brokers: reading resumed in about 20 s in the [first run](https://github.com/nine11-tech/CIRRUS/tree/9e62226b60dd0e12e006290cf1b05f7e49616ccd/docs/evidence/sprint-3/S03-23.md) and about 34 s in a [later run](https://github.com/nine11-tech/CIRRUS/pull/206#issuecomment-8165175732). | A few synthetic rows. The planned version has a single instance of each. |
| [High availability option of the Helm chart](https://github.com/nine11-tech/CIRRUS/pull/212), disposable k3s, December 29 | Complete sequence 25/25 and change from the simple version to the HA version 13/13. Isolation of an instance in 2 s. Over 429 samples, never more than one instance accepting writes. | PR not merged, option disabled by default. A single node, not on DevStack, memory not measured. |
| [Retries and duplicates](https://github.com/nine11-tech/CIRRUS/tree/9e62226b60dd0e12e006290cf1b05f7e49616ccd/docs/evidence/sprint-3/S03-05.md), temporary Kafka | Duplicates ignored and invalid messages set aside. | Criterion partially met. |
| [Observability](https://github.com/nine11-tech/CIRRUS/tree/9e62226b60dd0e12e006290cf1b05f7e49616ccd/docs/evidence/sprint-3/S03-14.md) | Logs, metrics, traces and alerts linked by the same identifier. | Synthetic adapters. |
| [Helm installation](https://github.com/nine11-tech/CIRRUS/tree/9e62226b60dd0e12e006290cf1b05f7e49616ccd/docs/evidence/sprint-3/S03-21.md), local k3s, December 23 | PostgreSQL, Kafka and the gateway worked. | **None of the five services started** during this test. |
| [Helm installation of the application](https://github.com/nine11-tech/CIRRUS/issues/58#issuecomment-8124863284), local k3s, December 27 | `helm install` finished in 5 min 20 s. Auth, Students, Attendance and its finalizer, Notifications, the reading part of Recognition, the interface, PostgreSQL and Kafka ready behind the gateway (TLS 1.3, wrong name refused). The digests of the 9 pods equal the pinned versions. The test found the loss of the Kafka topics at restart, fixed by [PR 210](https://github.com/nine11-tech/CIRRUS/pull/210). | A single node, synthetic Keystone, local registry and images built before the published version `4615b4d`. The recognition service did not start (no node and no model). No Swift traffic. |

### Group 3: not proven on DevStack

- **Complete application.** Neither of the two clean installations of the application that our plan requires is proven.
- **Real workflow.** No complete run, from photo to CSV, on the deployed system.
- **Identification of the students.** The service does not do it yet, neither on DevStack nor locally.
- **Published images.** The published web image contains the old interface. No published image contains the new one.
- **Loaded model.** The service does not publish the checksum of the files that are really loaded. We have no accepted evidence of the model used at run time.
- **Burst of photos.** The scaling and the exact count of the jobs remain to be observed.
- **Security in place.** End-to-end TLS, encryption and automatic deletion of the photos have not been verified with the application. PostgreSQL has no TLS in the current version.
- **Failures and rollback.** No test on the designated PC.
- **Final acceptance.** Still missing: the final performance targets, the workflow done by an outside person, the rehearsal with five speakers, the video and the test of the backup copy.

## 7. Answer to the requested concepts

| Concept from the [brief](https://github.com/nine11-tech/CIRRUS/tree/9e62226b60dd0e12e006290cf1b05f7e49616ccd/docs/source/requirements.txt) | What we did | Level of proof |
|---|---|---|
| Microservices | Five services, REST contracts and events | Local, then partial tests |
| OpenStack base | Six services verified on DevStack | Isolated test |
| Docker and Kubernetes | Seven published images and a Helm chart | Partial installation, local k3s |
| IaaS, PaaS, SaaS | Choices justified in section 2 | Design |
| Swift storage | Private containers, separate access, expiry | Isolated tests |
| PostgreSQL | Four schemas, migrations and audit | Local |
| Kafka | Four topics, each with an error queue | Isolated tests |
| Autoscaling | KEDA, from 1 to 3 instances | Isolated test |
| High availability | Recovery of PostgreSQL and Kafka tested separately | Isolated test, a single PC |
| Security and GDPR | Keystone, secrets, partial TLS, data rules | Partial, no compliance claimed |
| Observability | Logs, metrics, traces, alerts | Synthetic data |
| CI/CD | Automatic checks and built images | Automatic deployment not proven |
| Costs | Sizing and limited retention | Real costs not measured |

## 8. Difficulties

| Difficulty | What we did |
|---|---|
| Swift and Heat were absent from the initial DevStack. | Added in place on December 5. The version differs from the one pinned in the repository: clean reinstallation to be done. |
| A first copy of Terraform created two containers with wrong names. | Check that they were empty, targeted deletion, then the right module applied. |
| The security group removed the outbound rules: machines without outside access. | Limit documented. An explicit outbound rule is necessary. |
| Access to Swift with limited rights returned a 500 error on December 21. | Two settings added in the authentication component of Swift, then successful test. |
| A concurrency error in PostgreSQL let a late result pass. | Locking fixed and tests with simultaneous transactions. |
| The first TLS test of Kafka gave a misleading result. | Test corrected to see the real cause of the refusal, then 11 cases passed. |
| A password with a line break blocked the migrations. | Cause found during the Helm test and added to the documentation. |
| First local continuous integration failed: OpenCV absent, file permissions too broad. | Environment corrected, then successful rerun. |
| The memory and the disk of the PC limit the tests. | A single database instance and a single broker, protected reserve, check before each operation. The analysis of a sudden stop of VMware is still open. |

Evidence: records of [December 5](https://github.com/nine11-tech/CIRRUS/tree/9e62226b60dd0e12e006290cf1b05f7e49616ccd/docs/evidence/sprint-2/S02-17-live-run-2026-12-05.md), [December 6](https://github.com/nine11-tech/CIRRUS/tree/9e62226b60dd0e12e006290cf1b05f7e49616ccd/docs/evidence/sprint-2/S02-18-live-terraform-2026-12-06.md) and [December 21](https://github.com/nine11-tech/CIRRUS/issues/148#issuecomment-7916672354), of the [Helm test](https://github.com/nine11-tech/CIRRUS/tree/9e62226b60dd0e12e006290cf1b05f7e49616ccd/docs/evidence/sprint-3/S03-21.md) and of the [TLS test](https://github.com/nine11-tech/CIRRUS/tree/9e62226b60dd0e12e006290cf1b05f7e49616ccd/docs/evidence/sprint-3/S03-22-kafka-tls-k3s-2026-12-23.md).

## 9. Next steps

1. **Identify the students**: add the comparison with the enrolled students, then measure it on authorized data.
2. **Protect PostgreSQL**: add TLS and prove that plaintext connections are refused.
3. **Publish the new interface** in new images reviewed by the team.
4. **Deploy on DevStack**: prepare the three machines, do two clean installations, keep the evidence.
5. **Prove the real workflow**, from photo to CSV, then a burst where each job is counted.
6. **Complete the services**: reading of the event by Attendance (issue 188) and access reserved for the owner of the session (issue 198).
7. **Test the failures** and the return to a previous version, then set the speed targets on the designated PC.
8. **Finish the acceptance**: test by an outside person, rehearsal with five speakers, ten-minute video, tested backup copy.
9. **Obtain the GDPR agreements** before any real data.

## 10. Use of AI tools

The brief allows AI and asks for the prompts for the deployment and for the creation of the storage with Terraform. The extracts that we have are in the appendix. The project records and the answers received name two tools: **Claude**, from Anthropic, and **OpenAI Codex**.

| Tool | Use found in the project records and the answers |
|---|---|
| Claude | R5: most of R5’s work, from November 22 to December 30 (details below). R1, with Claude Code: REST mode of the interface, local test environment and related fix (R1, December 21, model Opus 5.5). Help with code reviews (R1). French versions of the PowerPoint presentation, of this report and of the guide (R1, December 30). |
| OpenAI Codex | Attendance service: code, tests and documentation ([R3](https://github.com/nine11-tech/CIRRUS/tree/9e62226b60dd0e12e006290cf1b05f7e49616ccd/docs/evidence/sprint-3/S03-01.md)). Preparation of the recovery after a failure (R3, December 28). Rehearsal of the project installation (R3, December 11). Checks and reviews (R1). Local rehearsal, screenshots and English draft of this report (R1, December 30). |

On December 31, R1 used Claude to translate the documents into English. Numbers, commit IDs, links and limits were compared with the French version. Ismail [checked the English text](https://github.com/nine11-tech/CIRRUS/pull/219#pullrequestreview-6573648730). We have no confirmation from the other members.

Two tasks of R3, [data retention](https://github.com/nine11-tech/CIRRUS/tree/9e62226b60dd0e12e006290cf1b05f7e49616ccd/docs/evidence/sprint-3/S03-07.md) and [observability](https://github.com/nine11-tech/CIRRUS/tree/9e62226b60dd0e12e006290cf1b05f7e49616ccd/docs/evidence/sprint-3/S03-14.md), mention “an OpenAI coding assistant” without naming the product.

### Answer from R5

Ismail [answered on December 30](https://github.com/nine11-tech/CIRRUS/issues/75#issuecomment-8237546678). Ismail used Claude for most of the R5 work:

- **Helm chart and platform**: chart, checks, TLS, gateway, KEDA, wiring of the services, HA option.
- **Images and deployment**: reproducible images, January 3 kit, check of the image registry, fix of the `--verify` option, publication and rollback.
- **Kafka and services**: topics and checks, Notifications, fix of the Kafka directory.
- **Continuous integration and tools**: version file, Compose profiles, automatic checks, approval check and checkpoint tool.
- **Tests and rehearsals**: tests, mutations, tests on local k3s, rebuild of the published images.
- **Reviews and texts**: first reviews of the team’s PRs, drafts of Ismail’s PR descriptions and comments. Ismail read and approved each text before it was published.

How Ismail kept control, according to the answer: each change was tested by commands in Linux containers, with the results in each PR. The assistant received no real credentials and no student data. It deployed nothing on the designated PC and created no resource on DevStack. Ismail decided each merge. Anass published the images, not the assistant.

**No answer was received** to the [question of December 30](https://github.com/nine11-tech/CIRRUS/issues/75#issuecomment-8236739421): Khalid (assistant used on December 5 and 6), Hamza (exact name of the “OpenAI coding assistant”) and Anass (tools used and for what).

**What the records do not say.** They do not name the assistant that received the prompts of December 5, nor the one used for Terraform on December 6. They do not give the exact version of Codex. No trace of AI use was found for R4, which does not prove that no AI was used.

**What the AI did not do.** The preparation of this report and of the demonstration deployed nothing and created no Swift resource. The versions recorded for the test of December 6 are Terraform 1.17.1 and the OpenStack provider 3.4.0.

---

## Appendix: deployment and Terraform prompts

Here are the eight extracts kept in the [archive of December 5, 2026](https://github.com/nine11-tech/CIRRUS/tree/9e62226b60dd0e12e006290cf1b05f7e49616ccd/docs/evidence/sprint-2/S02-18-prompt-log-2026-12-06.md). The times are in UTC. The texts are copied exactly as they were written, with their mistakes and their cuts. They are about the existing OpenStack environment, the check of the services and the start of a temporary machine.

**14:31:18**

```text
yes already swift and heat was absent
```

**14:46:05**

```text
oki prepare the plan first based on deep search of trusted resources ...
```

**14:49:40**

```text
no we should find an easy method to do this without any frech vm or....
```

**18:23:08**

```text
i restarted the VM so start every thing now and wait unitil the envirment is ready and give me a to do list next tasks
```

**18:29:54**

```text
check now before starting if everything is ready if not give me the required command to do it
```

**18:49:47**

```text
FreeGiB TotalGiB
------- --------
105.26   475.82

SO WHATS NEXT
```

**18:50:16**

```text
oki start
```

**18:57:56**

```text
oki give me the plan for whats next
```

### Terraform prompts of December 6

The original prompts of December 6 were not found in the project archive. We asked for them on December 30 and had no answer before this delivery. This part of the brief is not complete.

The commands and the results are kept in the [Swift module](https://github.com/nine11-tech/CIRRUS/tree/9e62226b60dd0e12e006290cf1b05f7e49616ccd/infrastructure/terraform/swift-containers/main.tf) and the [record of December 6](https://github.com/nine11-tech/CIRRUS/tree/9e62226b60dd0e12e006290cf1b05f7e49616ccd/docs/evidence/sprint-2/S02-18-live-terraform-2026-12-06.md), but they do not replace the requested text. We did not reconstruct it.

*The links in this report open the project’s GitHub repository, which is public. No account is needed.*
