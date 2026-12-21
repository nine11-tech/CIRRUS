# R1 REST walkthrough stack (S03-24)

A local rehearsal of the teacher walkthrough against the real Auth, Students and
Attendance services, using the `VITE_API_MODE=rest` UI build. It uses synthetic
data only. It is **not** S03 evidence and **not** a DevStack deployment.

It reuses the S02-19 SAIO rehearsal building blocks (#37, run `8656df775660`):
`tests/integration/checkpoint1_postgres.py`, which provides the pinned PostgreSQL
and `database/migrate.py`, and `checkpoint1_swift.py`, which provides the pinned
Swift all-in-one with TLS and TempAuth. Both are loaded from the `--tree` checkout.

| Component | Kind | Source |
| --- | --- | --- |
| PostgreSQL + all migrations | real, pinned image | `--tree` `database/migrate.py` |
| Swift (SAIO, TLS, TempAuth) | real, pinned image | `checkpoint1_swift.py` |
| Auth `/api/v1/auth` | real service | `services.auth.http.auth_server` |
| Students `/api/v1/students` | real service, seeded through its own API | `services.students.http.students_server` |
| Attendance `/api/v1/attendance` | real service (PR #147 CLI, S02-19 uploader) | `python -m services.attendance --factory r1_identity:attendance_config` |
| Keystone `/identity/v3/auth/tokens` | **stand-in** | `r1_services.py keystone`: one synthetic teacher password |
| Token validation in each service | **stand-in** | `r1_identity.py`: per-run random tokens mapped to fixed synthetic grants |
| Recognition `/api/v1/recognition` | **stand-in**, disable with `--no-recognition-standin` | `r1_services.py recognition`: contract example detections, bound to photos Attendance reports as stored |
| Same-origin gateway | harness | `r1_services.py gateway`: static UI plus reverse proxies |

## Run

On a Linux host with Docker, openssl and Chromium:

```bash
git worktree add --detach ../pr147 <PR #147 head>          # Attendance runtime
python3.13 -m venv /path/to/venv                            # host processes
/path/to/venv/bin/pip install --require-hashes -r <subset of the locks: psycopg, jsonschema stack>
# Attendance's photo decoding needs the lock's numpy/OpenCV wheels, which exist only for
# CPython 3.12. Build a local image from python:3.12-slim with libpq5 plus
# `pip install --require-hashes -r services/attendance/requirements.lock -r tests/contracts/requirements.lock`,
# for example tagged cirrus-r1-py312:local.
(cd apps/web && VITE_API_MODE=rest npx vite build --outDir /tmp/r1-dist)
/path/to/venv/bin/python -B tests/integration/r1_rest/r1_stack.py --tree ../pr147 \
  --ui-dist /tmp/r1-dist --attendance-image cirrus-r1-py312:local -- \
  sh -c 'cd apps/web && R1_REPORT=/tmp/r1.json npx playwright test -c playwright.rest.config.ts'
```

The runner prints `{"ready": URL}` and runs the command with `R1_BASE_URL`,
`R1_USERNAME`, `R1_PASSWORD` and `R1_PROJECT_ID`. It then prints a JSON record
with images, migrations, the services and whether each is real, database counts
after the run, and cleanup status. Without a command it waits for Ctrl+C. Every
container, process and the run folder are removed at exit.

## Known deviations from a deployment

- Keystone and token validation are stand-ins. The real
  `services.auth.keystone` validator grants only `attendance.upload`.
  It cannot yet authorize `/auth/me`, Students reads or the other Attendance
  actions for a live teacher.
- No Recognition HTTP service exists on dev or in #147. The recognition worker's
  models are not on this host, and Kafka is not started. The `photo.stored` and
  finalization outbox rows are written but not published.
- Students and Attendance connect as the database superuser, not least-privilege roles.
- Host processes run on Python 3.13. Attendance runs on 3.12.16 in a local image
  built from the floating `python:3.12-slim` tag. The #37 rehearsal used 3.12.13.
