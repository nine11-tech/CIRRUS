# R1 REST walkthrough stack (S03-24)

Run the teacher walkthrough with synthetic data and MSW disabled. This local
rehearsal does not establish designated-host acceptance.

| Component | What runs |
| --- | --- |
| Auth and Students | Current checkout. Seed the roster through Students HTTP. |
| Attendance | **Temporary substitute for merged dev**. The separate #147 checkout supplies its real CLI and attendance/003 migration. |
| PostgreSQL and Swift | Pinned S02-19 PostgreSQL and TLS SAIO with TempAuth. Apply current migrations, then the extra #147 SQL in the disposable database. |
| Recognition | Current checkout's `python -m services.recognition`. The API reads recognition.results with SELECT. The worker uses SELECT and INSERT. AttendanceBindings verifies the local TLS proxy and checks session and photo via REST. |
| Browser gateway | Local static server and same-origin proxies, independent of production ingress. |
| Keystone and authorization | **Stand-ins** for /identity/v3 issuance and revocation, teacher role and service grants. Per-run tokens with fixed permissions. DELETE acknowledges without invalidating tokens. |
| photo.stored | **Stand-in transport**. The Attendance store reads unpublished envelopes. A local loop passes them to RecognitionWorker without Kafka or acknowledgements. No recognition.completed or attendance.generated delivery. |
| Inference | **Stand-in detections** from the completed OpenAPI example. The worker actually retrieves the PNG from Swift, checks its digest, decodes it and saves via PostgresResults. No model runs. |

## Run

Use Linux with Docker, OpenSSL, a Chromium installation and the locked web
dependencies. The host Python needs psycopg and the contract validation stack.
The local Python 3.12 image needs libpq5 and the hash-locked Attendance and
contract requirements for OpenCV decoding in both Attendance and the worker.
The example assumes the local image and #147 Git object already exist.

```bash
git worktree add --detach .local/pr147-runtime 6e5c084b15022760f2c75869efff41acab3a54a4
(cd apps/web && VITE_API_MODE=rest npm run build -- --outDir ../../.local/dist-rest)
export CIRRUS_CHROMIUM_PATH="$(command -v chromium)"
python3 -B tests/integration/r1_rest/r1_stack.py --tree .local/pr147-runtime \
  --ui-dist .local/dist-rest --attendance-image cirrus-r1-py312:local -- \
  sh -c 'cd apps/web && R1_REPORT="$PWD/../../.local/rest.json" node_modules/.bin/playwright test -c playwright.rest.config.ts'
```

The runner supplies R1_BASE_URL, R1_USERNAME, R1_PASSWORD and R1_PROJECT_ID
to the child command. Without a command it waits for Ctrl+C. Inspect its
final JSON for process exits, migrations, row counts and cleanup. Keep logs
private. The runner fails on a mismatch between stored photo and result counts.

The API can return an empty discovery list until the terminal result commits.
The walkthrough separately probes job-by-ID and premature export after reopening
the complete review. The second test intercepts draft writes to simulate faults.

Students and Attendance use separate schema-scoped logins. The relay has
read-only access to the two upload tables. The administrator performs setup
and final checks only. Browser reports keep route templates with IDs replaced by {id}.
Processes still share a private run directory and OS user. This rehearsal
cannot establish production credential isolation or live role grants.

## S04-07 deployment runner against this stack

`acceptance_standin.mjs` runs `npm run test:acceptance -- --mode deployment`
through a loopback TLS front with a throwaway CA. It checks six cases: pass,
CSV mismatch, missing provenance, unreachable service, refused login, and a
roster failure after sign-in that must still sign out.
Its provenance file is synthetic. The model checksums repeat the lock and the
image digests describe no image. Every report is labelled `stand_in` with
`deploymentEvidence: false`. Reports go to `.local/acceptance/standin/`.

```bash
python3 -B tests/integration/r1_rest/r1_stack.py --tree .local/pr147-runtime \
  --ui-dist .local/dist-rest --attendance-image cirrus-r1-py312:local -- \
  node tests/integration/r1_rest/acceptance_standin.mjs
```
