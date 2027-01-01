# R1 REST walkthrough stack (S03-24)

Run the teacher walkthrough with synthetic data and MSW disabled. This local
rehearsal does not establish designated-host acceptance.

| Component | What runs |
| --- | --- |
| Auth and Students | Current checkout. Seed the roster through Students HTTP. |
| Attendance | Current checkout's `python -m services.attendance --factory` (#147, in dev). |
| PostgreSQL and Swift | Pinned S02-19 PostgreSQL and TLS SAIO with TempAuth. The migration chain is applied once by the current checkout's `database/migrate.py`. |
| Recognition | Current checkout's `python -m services.recognition`. The API reads recognition.results with SELECT. The worker uses SELECT and INSERT. AttendanceBindings verifies the local TLS proxy and checks session and photo via REST. |
| Browser gateway | Local static server and same-origin proxies, independent of production ingress. |
| Keystone and authorization | **Stand-ins** for /identity/v3 issuance and revocation, teacher role and service grants. Per-run tokens with fixed permissions. DELETE acknowledges without invalidating tokens. |
| photo.stored | Attendance's own photo dispatcher, started by its factory HTTP mode, reads the outbox and marks rows published after delivery. **Stand-in producer and broker**: `HandOffProducer` POSTs each record over local HTTP to `r1_worker`, whose 204 reply is the delivery acknowledgement, and the real RecognitionWorker consumes it. No Kafka, partitions, offsets or lag. No recognition.completed or attendance.generated delivery. |
| Inference | **Stand-in detections** from the completed OpenAPI example. The worker actually retrieves the PNG from Swift, checks its digest, decodes it and saves via PostgresResults. No model runs. |

## Run

Use Linux with Docker, OpenSSL, a Chromium installation and the locked web
dependencies. The host Python needs psycopg and the contract validation stack.
Attendance and the worker run in a local Python 3.12 image, because the locked
OpenCV wheels exist only for that version. The [Dockerfile](Dockerfile) installs libpq5
and the hash-locked Attendance and contract requirements. Its build needs network access.

```bash
docker build -t cirrus-r1-py312:local -f tests/integration/r1_rest/Dockerfile .
(cd apps/web && VITE_API_MODE=rest npm run build -- --outDir ../../.local/dist-rest)
export CIRRUS_CHROMIUM_PATH="$(command -v chromium)"
python3 -B tests/integration/r1_rest/r1_stack.py \
  --ui-dist .local/dist-rest --attendance-image cirrus-r1-py312:local -- \
  sh -c 'cd apps/web && R1_REPORT="$PWD/../../.local/rest.json" node_modules/.bin/playwright test -c playwright.rest.config.ts'
```

This checkout supplies every service and all migrations. The runner stops if the
migration history does not list each migration exactly once.

`--tree PATH` is optional: it runs Attendance from another checkout, for example to test
an unmerged Attendance branch. The longer of the two migration chains is then used, and
the runner stops if they diverge or if a shared file differs.

The runner supplies R1_BASE_URL, R1_USERNAME, R1_PASSWORD, R1_PROJECT_ID and
R1_BROKER_URL to the child command. `POST R1_BROKER_URL/control/hold` makes the
stand-in broker refuse delivery (503) until `/control/release`; the dispatcher keeps
those rows unpublished and retries. Without a command it waits for Ctrl+C. Inspect its
final JSON for process exits, migrations, row counts and cleanup. Keep logs
private. The runner fails on a mismatch between stored photo and result counts,
or if any photo.stored outbox row stays unpublished.

The API can return an empty discovery list until the terminal result commits.
The walkthrough separately probes job-by-ID and premature export after reopening
the complete review. The second test intercepts draft writes to simulate faults. The late-result test
holds delivery, uploads photo A in one tab and photo B in a second tab, then
releases A: Attendance refuses A's result with 409 and the second tab continues with B.

Students and Attendance use separate schema-scoped logins. Attendance may update
only its photo selection and the outbox published timestamp beyond its runtime grants. It can
read `retention_jobs` and has no other right on the retention ledger (S03-07). After creating
the logins, the runner asks PostgreSQL for the effective rights and stops if they differ.
The harness runs no retention cleanup.
The worker has no Attendance database login. The administrator performs setup
and final checks only. Browser reports keep route templates with IDs replaced by {id}.
Processes still share a private run directory and OS user. This rehearsal
cannot establish production credential isolation or live role grants.

## S04-07 deployment runner against this stack

`acceptance_standin.mjs` runs `npm run test:acceptance -- --mode deployment`
through a loopback TLS front with a throwaway CA. It needs `certutil`
(`libnss3-tools`), or `CIRRUS_CERTUTIL_PATH` set to it. It checks nine cases: pass,
the #61 checkpoint plan with two unknown faces, CSV mismatch, image digest mismatch,
image reference mismatch, missing provenance, unreachable service, refused login, and a
roster failure after sign-in that must still sign out.
Its provenance file is synthetic. The model checksums, image digests and
image references repeat the configured pins. An image that is not built yet gets a made-up digest, which only
a stand-in accepts. Every report is labelled `stand_in` with
`deploymentEvidence: false`. Reports go to `.local/acceptance/standin/`.

```bash
python3 -B tests/integration/r1_rest/r1_stack.py \
  --ui-dist .local/dist-rest --attendance-image cirrus-r1-py312:local -- \
  node tests/integration/r1_rest/acceptance_standin.mjs
```
