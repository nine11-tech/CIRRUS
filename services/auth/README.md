# CIRRUS Auth · S02-04

This service implements the existing S01-08 Auth operations with an injectable
Keystone validator. The local server uses the Python standard library and the
repository's locked JSON Schema validator. Keystone remains the identity
authority. The application has no account store, passwords or token issuing.

| Operation | Authorization and response |
|---|---|
| `GET /api/v1/auth/me` | Requires `auth.self.read`. Returns the verified subject ID, project ID, contract roles and assigned module IDs that resolve to the verified project. |
| `POST /api/v1/auth/access-checks` | Requires the caller's `auth.access-check` self grant to invoke. Takes the contract's `module_id` and `action` and returns `{"allowed": true}` or `{"allowed": false}`. Checking `auth.access-check` evaluates the self grant for an assigned module in the caller's project. Resource actions use their contract rules and grants. |

Both operations require a valid `X-Correlation-ID`. The POST also requires a
valid `Idempotency-Key` header. It performs a fresh read-only check with no
durable effect. An optional body correlation ID must match the header. The
contract controls field names, accepted actions, and role names.

[OpenAPI Auth v1](../../contracts/http/v1/auth.openapi.json) · [HTTP authorization and scope](../../contracts/README.md#http-errors-concurrency-and-human-review)

## Delivery scope and issue #22

PR #106 is related to [issue #22](https://github.com/nine11-tech/CIRRUS/issues/22)
and delivers the canonical S02-04 auth/RBAC scope. It does not close the broader
deliverable line currently recorded on that issue.

The two S02-04 acceptance criteria are exercised by synthetic HTTP requests:
allowed and denied requests use the fake Keystone validator; restricted
operations distinguish 401 from 403 and do not return privileged credentials.
The standalone service serves the two Auth routes listed above. Protected
Students and Notifications handlers in the tests are synthetic fixtures for
the reusable authorization guard, not implementations of those services.

| Deliverable mentioned in issue #22 | Tracking and boundary |
|---|---|
| Application authentication and scoped RBAC | S02-04 / PR #106: Auth routes, reusable guard, fake validator and HTTP regression evidence. |
| Students, modules and PostgreSQL roster import | [S02-05 / #23](https://github.com/nine11-tech/CIRRUS/issues/23); not delivered or closed by this PR. |
| Migrations, fixtures, sensitive-edit audit and rollback | [S02-06 / #24](https://github.com/nine11-tech/CIRRUS/issues/24); not delivered or closed by this PR. |
| Attendance service and official-roster reconciliation | [S03-01 / #38](https://github.com/nine11-tech/CIRRUS/issues/38); not delivered or closed by this PR. |

The [canonical roadmap](../../roadmap.html#s02-04) assigns Students and migrations
to separate issues and does not expand S02-04 into those implementations.
Keep #22 open until maintainers reconcile its broad deliverable line with that
tracking. No roadmap acceptance criterion, dependency or ownership is changed.
Real Keystone validation and deployment remain integration work.

See the [integration evidence](../../docs/evidence/sprint-2/S02-04.md).

## Trusted identity and authorization

The HTTP adapter parses one Bearer credential and passes it to
`TokenValidator.validate`. The adapter returns the current verified
`Identity` for one Keystone subject and scoped project. Only that identity can
supply roles and action grants. The HTTP boundary requires a boolean human
flag, contract IDs, frozensets of known roles and permissions, and a dictionary
of module IDs to permission frozensets. It also validates recipient IDs and
delegated subject collections returned by trusted resource resolvers. Client
identity, role, project and module headers have no effect on the decision.

Services can reuse `Identity`, `Scope`, `allows` and the HTTP `Operation`
binding in `services.auth`. The owning service resolves the actual target
module and project from its records, or uses its configured administration
project for project-level operations. The gate consumes the OpenAPI
`x-authorization` rule and checks the required action alongside the role
and trusted resource scope. The notification status gate adds recipient or
delegation checks for teachers. The advisory access check reports module grants.
Each resource request independently enforces operation and recipient scope.

- A `teacher` needs the specified action on the assigned module in the scoped project.
- An `admin` needs explicit grants. Students and module creation require a human
  administrator with `students.manage` on the configured administration project.
- A synthetic `student` credential is recognized and denied on the tested
  protected operations. S01-08 v1 defines academic student records and grants no
  student role access on these operations, including Auth's identity route.
- The existing `worker` role requires action-specific grants and must satisfy
  the applicable service-only or human-only restriction.

With a valid correlation header, **401** means the bearer credential is
missing, malformed, unknown, expired or revoked. **403** means the authenticated
subject lacks an eligible role, required action, or target scope. Malformed
requests return **400**. Malformed identity or scope data and validation
dependency failures return **503** and the
protected handler is never called. Errors carry only the contract code and
correlation ID, and credentials are excluded from responses and request logs.

## Local synthetic run

Install the existing lock from the repository root and opt in to the fake
validator. The CLI binds to 127.0.0.1 and requires all three settings below.

```sh
python3 -m pip install --require-hashes -r tests/contracts/requirements.lock
CIRRUS_AUTH_MODE=fake CIRRUS_ENV=development CIRRUS_DATA_MODE=synthetic \
  python3 -m services.auth --port 8080
```

In a second shell from the repository root, derive an opaque synthetic
credential at runtime and call the existing route.

```sh
curl -sS http://127.0.0.1:8080/api/v1/auth/me \
  -H 'X-Correlation-ID: synthetic-auth-demo' \
  -H "Authorization: Bearer $(python3 -c 'from services.auth.fake import demo_credential; print(demo_credential("teacher"))')"
```

The fake adapter has deterministic `teacher`, `admin`, `student`, `expired`
and `revoked` profiles. Other credentials are unknown. These public synthetic
profiles use a fixed clock and require zero service secrets. The test suite
uses the same HTTP adapter with trusted synthetic resource resolvers and
effects for Students module and current roster reads, administrator-only student creation and
Notifications status reads. The standalone command serves the two Auth routes.

```sh
python3 -m unittest tests.test_auth_rbac -v
make validate
make test
```

## Keystone integration

The real adapter will validate the subject credential and resolve current
role/action assignments through Keystone and trusted resource metadata.
Its scoped service credentials belong in server-side environment variables or
the deployment secret store and must never be forwarded to clients. Configure
the least-privilege Keystone access, project and module bindings, TLS and
sanitized operational logging with R2 before deployment. This MVP requires
neither a running Keystone installation nor PostgreSQL.
# S03-14 instrumentation

auth_server accepts optional Telemetry for structured request observations,
validated correlation and W3C propagation. The development CLI opts in with
CIRRUS_OBSERVABILITY_ENABLED=true under its existing synthetic/fake-mode guards.
Keystone authorization remains separate. See the
[runbook](../../docs/operations/observability.md).
