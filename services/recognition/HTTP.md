# Recognition HTTP read API

Relates to [integration checkpoint 2](https://github.com/nine11-tech/CIRRUS/issues/61).
Implements the three GET routes in
[Recognition OpenAPI](../../contracts/http/v1/recognition.openapi.json).
See [read-model ADR](../../docs/decisions/0007-recognition-read-model.md) for
scope, authorization and retained limitations.

## Database and ownership

Apply `database/migrate.py apply --database <explicit-database>` using the normal
migration administrator; it includes `recognition/001_results.sql`. The worker
and API never apply DDL at startup. Supply separate owner-only DSN files using
`CIRRUS_RECOGNITION_DSN_FILE` in each process. Grant the worker SELECT/INSERT on
recognition.results, and the API only SELECT. Both need schema USAGE; neither
needs another service's database privileges. Treat candidate identity IDs as
sensitive data; the deployment owner must apply the retention and backup policy.

Example grants (role names must match the reviewed deployment):

```sql
GRANT USAGE ON SCHEMA recognition TO recognition_worker, recognition_api;
GRANT SELECT, INSERT ON recognition.results TO recognition_worker;
GRANT SELECT ON recognition.results TO recognition_api;
```

Install the existing hash-locked attendance runtime and recognition experiment
requirements in the service interpreter; libpq5 is required. Do not put DSNs,
bearers, weights, photos or embeddings in Git or shell arguments.

## Run the API

Configure:

| Variable | Meaning |
| --- | --- |
| `CIRRUS_RECOGNITION_DSN_FILE` | Absolute private file containing the API read-only DSN |
| `CIRRUS_RECOGNITION_PROJECT_ID` | Trusted project configured by deployment |
| `CIRRUS_RECOGNITION_AUTH_FACTORY` | `services.auth.keystone:recognition_validator`: teachers through their verified group, Attendance through the private service map |
| `CIRRUS_ATTENDANCE_BASE_URL` | Verified HTTPS URL ending in `/api/v1/attendance` |
| `CIRRUS_ATTENDANCE_CA_FILE` | CA bundle for that service endpoint |
| `CIRRUS_KEYSTONE_SERVICE_CREDENTIAL_FILE` | Private application credential of the recognition-service user (role `worker`). The bearer for Attendance reads is obtained with it and renewed before expiry |
| `CIRRUS_RECOGNITION_ATTENDANCE_TOKEN_FILE` | Tests only: a fixed bearer file, never renewed. Set exactly one of these two variables |
| `CIRRUS_RECOGNITION_BIND_HOST` / `CIRRUS_RECOGNITION_PORT` | Default `127.0.0.1:8003`; expose only through approved TLS networking |

The factory also uses the other `CIRRUS_KEYSTONE_*` settings and
`CIRRUS_ATTENDANCE_MODULE_SCOPES_FILE`; see the
[Auth README](../auth/README.md#keystone-integration). It grants only `recognition.read`.

**Owner rule (#198):** reads need `recognition.read` on the module, and a caller with the
teacher role must also be the session's owner. Recognition learns the owner from
Attendance's `GET /sessions/{session_id}`, which returns `owner_id` only to service
identities. Another teacher of the same module gets 403, and so does a teacher when the
owner is missing. Service identities (role `worker`), such as Attendance for
reconciliation, keep module-level reads.

Run `python -m services.recognition`. `/healthz` checks database connectivity.
No model cache or image bytes are needed in the API process. The deployment must
provide HTTPS termination; the bind socket itself is HTTP. Identity proposals
are never logged and responses use Cache-Control:no-store.

## Persist worker results

In the existing `python -m services.recognition.consumer` environment, set
`CIRRUS_RECOGNITION_PERSIST_RESULTS=1` and the worker's private write-capable
`CIRRUS_RECOGNITION_DSN_FILE`. Keep its existing Kafka/Swift/model settings.
The default model factory returns structured detections in this mode. Without an
enrolled-identity backend they are unknown and must be resolved by a human.
A custom recognizer must return `RecognitionOutput` with contract-valid candidates;
a legacy outcome string cannot silently become a persisted empty recognition result.
The opt-in leaves the S02-19 consumer mode unchanged.

## Verify locally

```sh
python -m unittest discover -s tests -p 'test_recognition*.py'
CIRRUS_RECOGNITION_POSTGRES_TESTS=1 python -m unittest discover -s tests -p test_recognition_read_store.py
```

The latter starts/removes an exclusively owned pinned PostgreSQL container with
synthetic data and loopback-only networking. Production databases are not used.
The schema is tested for restart visibility, duplicate delivery, immutable
bindings and a reader role unable to write. HTTP/TLS tests cover authorization,
revocation, binding drift, malformed documents, redirects and wrong hostname.
These checks do not replace #61's designated-host full-flow and burst tests.
