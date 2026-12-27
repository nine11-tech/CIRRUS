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
  With Keystone this is the role `cirrus-admin`, never OpenStack's `admin`: see
  [Roster administrator](#roster-administrator).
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

## Start the service

```sh
python3 -B -m services.auth
```

All settings come from the environment and all are required. A missing or wrong one stops the start with
one line that names the problem and never the value. Identities come only from Keystone (`auth_validator`).

| Setting | Meaning | Private file |
|---|---|---|
| `CIRRUS_AUTH_BIND_HOST` | Address to listen on, for example `0.0.0.0` in a container. Accepts an IPv4 address or a host name only, never IPv6. | no |
| `CIRRUS_AUTH_PORT` | Port, 1 to 65535 | no |
| `CIRRUS_KEYSTONE_VALIDATION_CREDENTIAL_FILE` | See [Keystone integration](#keystone-integration) | yes |
| `CIRRUS_KEYSTONE_CA_FILE` | CA bundle for Keystone | no |
| `CIRRUS_KEYSTONE_SERVICE_PROJECT_ID` | Project of the validation credential | no |
| `CIRRUS_ATTENDANCE_MODULE_SCOPES_FILE` | Module to project and role | yes |

- The service speaks plain HTTP. Expose it only through the approved TLS gateway.
- `GET /healthz` answers `{"status": "ok"}` without a token when the process serves requests. It does not
  ask Keystone, so a Keystone failure gives 503 on the API but leaves the pod ready.
- SIGTERM stops new requests, finishes those in progress and exits with 0. With a very slow Keystone this can
  take longer than the usual 30 s grace period.
- `CIRRUS_OBSERVABILITY_ENABLED=true` is optional and needs `CIRRUS_DATA_MODE=synthetic`.

## Local synthetic run

Install the existing lock from the repository root and opt in to the fake
validator. This mode binds to 127.0.0.1 and requires the option `--synthetic` and
all three settings below. Without `--synthetic` the command is the real service, and it
refuses to start with `CIRRUS_AUTH_MODE=fake`.

```sh
python3 -m pip install --require-hashes -r tests/contracts/requirements.lock
CIRRUS_AUTH_MODE=fake CIRRUS_ENV=development CIRRUS_DATA_MODE=synthetic \
  python3 -m services.auth --synthetic --port 8080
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

[keystone.py](keystone.py) validates every bearer with Keystone and decides its rights.
The decision and its limits are in [ADR 0008](../../docs/decisions/0008-access-rights.md).
The [real service](#start-the-service) uses it; the synthetic mode above does not.

Each service uses its own factory and receives only its own permissions:

| Factory in `services.auth.keystone` | Service | Teacher permissions | Roster administrator | Service identities |
|---|---|---|---|---|
| `auth_validator` | Auth | self rights and the whole teacher set, for `/me` and access checks | none | none |
| `students_validator` | Students | `students.read`, `students.roster.read` | `students.manage` on the project; `students.manage` and `students.roster.read` on its reviewed modules | from the private map |
| `live_attendance_validator` | Attendance | `attendance.create`, `.read`, `.upload`, `.reconcile`, `.review`, `.finalize`, `.export` | none | from the private map |
| `recognition_validator` | Recognition | `recognition.read` | none | from the private map |

A teacher needs a pure password token, not one from a Keystone trust, that holds `teacher` and none of `cirrus-admin`, `admin`, `student` or `worker`,
and a group with the module's role on the module's project. All of it is read again on every request.
The OpenStack role `admin` gives no rights in any factory, and removes those of a teacher or roster administrator.

A received service token needs the method `application_credential`, a user and project from the private map, and
`worker` as its only role. With any other role, known to CIRRUS or not (for example `reader`), it gets no rights.

| Variable | Meaning |
|---|---|
| `CIRRUS_KEYSTONE_VALIDATION_CREDENTIAL_FILE` | Private file: the validation credential, role `service` |
| `CIRRUS_KEYSTONE_CA_FILE` | CA bundle for Keystone |
| `CIRRUS_KEYSTONE_SERVICE_PROJECT_ID` | Project of the validation credential |
| `CIRRUS_ATTENDANCE_MODULE_SCOPES_FILE` | Private file: module to project and role. Used by all four factories |
| `CIRRUS_KEYSTONE_SERVICE_IDENTITIES_FILE` | Private file: the service map below. Without it, no service identity has rights |
| `CIRRUS_KEYSTONE_SERVICE_CREDENTIAL_FILE` | Private file: this service's own credential, role `worker`, for its calls to other services |

Private files are regular files owned by the service's user, mode 0400 or 0600, with one link and at most
16384 bytes. A ConfigMap or Secret volume mounted directly is refused, because Kubernetes mounts it through symlinks.

The service map lists Keystone user IDs. Permissions other than these three, unknown fields, repeated
values and modules missing from the module scopes file stop the process at startup:

```json
{"ATTENDANCE_USER_ID":  {"project_id": "PROJECT_ID", "modules": ["synthetic-module"],
                         "permissions": ["students.roster.read", "recognition.read"]},
 "RECOGNITION_USER_ID": {"project_id": "PROJECT_ID", "modules": ["synthetic-module"],
                         "permissions": ["attendance.read"]}}
```

[service_token.py](service_token.py) gives a service the bearer for its own calls. It uses the same JSON
fields as the validation credential file, requires a token with exactly the role `worker` on the CIRRUS
project, and renews it before expiry. A failure becomes 503. Attendance passes it to
`RestClient(origin, provider)` and Recognition to `AttendanceBindings(..., bearer_source=provider)`.

Keystone setup for the operator:

- one dedicated user per calling service, and one application credential each. Keep both apart from the
  validation and Swift credentials;
- each service user holds exactly one role on the CIRRUS project, `worker`, and the validation user exactly
  one on its service project, `service`. Count roles from groups and implied roles too: any extra role,
  also a harmless one such as `reader`, makes the token unusable and the calls fail with 503;
- create these application credentials without access rules. The validator does not send the header Keystone
  asks for when a token has them (not verified on the host);
- the validation credential must be allowed to validate tokens, read `/users/{id}/groups` and read
  `/projects/{id}/groups/{id}/roles`. Keystone's defaults allow only the first; see below.

### Roster administrator

The person who loads the official roster holds the Keystone role `cirrus-admin`. The rights and the reasons are in
[ADR 0008](../../docs/decisions/0008-access-rights.md#decision). The conditions are those of a teacher: a pure password
token, no trust, no other CIRRUS role (`teacher`, `admin`, `student`, `worker`), and a current group with `cirrus-admin` on
the project. There is no setting for it. The demo profile `admin` of the synthetic mode has more rights than this
person, who gets 403 on `/me`.

**NOT VERIFIED on a real Keystone.** The commands were checked only against the source of the OpenStack client and
Keystone, `stable/2026.1`.

**Create** (@khalidfaqir, in `bash`, logged in as the cloud administrator). Replace the first two values; the
module file must already list the module for this project. Keep the shell open: the other steps reuse the variables.

```bash
PROJECT_ID='REPLACE: ID of the CIRRUS project'
DOMAIN='REPLACE: domain of the CIRRUS users, for example Default'

openstack role create --description 'CIRRUS: load the official roster' cirrus-admin
GROUP_ID=$(openstack group create --domain "$DOMAIN" -f value -c id cirrus-roster-admins)
openstack role add --group "$GROUP_ID" --project "$PROJECT_ID" cirrus-admin
USER_ID=$(openstack user create --domain "$DOMAIN" --password-prompt -f value -c id cirrus-roster-admin)
openstack group add user "$GROUP_ID" "$USER_ID"
```

- Create the role without `--domain`. Keystone never puts a domain-specific role in a token.
- Give the role to the group only, and give this user no other role or group.
- Do not make another role imply `cirrus-admin`, nor the reverse.
- This user needs nothing new in Keystone's policy: CIRRUS makes the [same two group lookups](#keystone-policy-for-the-two-group-lookups)
  as for a teacher.

**Check.** The first command must show one line: the group, on the CIRRUS project. The second must show only `cirrus-admin`:

```bash
openstack role assignment list --role cirrus-admin --names
openstack role assignment list --user "$USER_ID" --effective --names
```

**Get the token** for the import, into a private file. The password is typed, never written in the command:

```bash
AUTH_URL='REPLACE: https://KEYSTONE/identity/v3'
CA_FILE='REPLACE: CA bundle of Keystone'
BEARER_PATH="$HOME/cirrus-roster-bearer"

( unset "${!OS_@}"; umask 077
  read -rsp 'Password of cirrus-roster-admin: ' OS_PASSWORD; echo
  export OS_IDENTITY_API_VERSION=3 OS_AUTH_TYPE=password OS_AUTH_URL="$AUTH_URL" OS_CACERT="$CA_FILE" \
    OS_USER_ID="$USER_ID" OS_PROJECT_ID="$PROJECT_ID" OS_PASSWORD
  openstack token issue -f value -c id > "$BEARER_PATH" )
```

The import helper of [#202](https://github.com/nine11-tech/CIRRUS/pull/202) accepts this file both as
`--read-token-file` and as `--admin-token-file`. A second run only reads and compares.

**Remove the user** when the helper has confirmed the roster:

```bash
rm -f -- "$BEARER_PATH"
openstack group remove user "$GROUP_ID" "$USER_ID"
openstack user delete "$USER_ID"
openstack role assignment list --role cirrus-admin --names     # still the group
openstack user list --group "$GROUP_ID"                        # must be empty
```

- If an import stops halfway, finish it with the same user. Students keeps one receipt per user and key, so another
  user gets 409 on the records that already exist.
- The empty group gives nobody rights. To remove everything, also run
  `openstack group delete "$GROUP_ID"` and `openstack role delete cirrus-admin`.

### When a Keystone call fails

The client gets 503. The service that made the call writes one line, for example
`Keystone group lookup failed: HTTP 403`:

- the operation is `service login`, `token validation`, `group lookup` or `role lookup`;
- the outcome is the HTTP status, `timeout`, or `no response` when the connection or its TLS check
  failed (for example a wrong CA file). `HTTP 200` means that Keystone answered, but CIRRUS refused the content.

The line never holds a token, an ID, a URL or a body. A caller who is only refused (401 or 403) writes nothing.

### Keystone policy for the two group lookups

**NOT VERIFIED on a real Keystone**; checked only with the `oslo.policy` rule engine. In the defaults of Keystone `stable/2026.1`, the release line of our
DevStack pin, the role `service` satisfies `identity:validate_token` but neither `identity:list_groups_for_user` nor
`identity:list_grants`. Both answer 403, and every teacher request then ends in 503. Do not give the validation
user `admin` or `reader`: it must hold exactly `service`. Instead, add this user, and no one else, to the two rules in
Keystone's `policy.yaml`:

```yaml
# Each rule is the unchanged stable/2026.1 default, plus the last line.
"identity:list_groups_for_user": >-
  (rule:admin_required)
  or (role:reader and system_scope:all)
  or (role:reader and domain_id:%(target.user.domain_id)s)
  or user_id:%(user_id)s
  or (role:service and user_id:VALIDATION_USER_ID)
"identity:list_grants": >-
  (rule:admin_required)
  or ((role:reader and system_scope:all)
  or (role:reader and domain_id:%(target.user.domain_id)s and domain_id:%(target.project.domain_id)s)
  or (role:reader and domain_id:%(target.user.domain_id)s and domain_id:%(target.domain.id)s)
  or (role:reader and domain_id:%(target.group.domain_id)s and domain_id:%(target.project.domain_id)s)
  or (role:reader and domain_id:%(target.group.domain_id)s and domain_id:%(target.domain.id)s))
  or (role:service and user_id:VALIDATION_USER_ID)
```

- Replace `VALIDATION_USER_ID` with the ID of the validation user, not its name.
- An override replaces the whole default. First compare the text with the host's own release
  (`oslopolicy-policy-generator --namespace keystone`) and merge it into an existing `policy.yaml`.
- These are the smallest rules Keystone offers, but they are wider than the two calls: the validation user can
  then list the groups of any user, and the roles of any user or group on any project or domain. It can change nothing.
- Check on the host: both lookups answer 200 for the validation user and 403 for another user with the
  role `service`, and `GET /v3/users` stays refused.
# S03-14 instrumentation

auth_server accepts optional Telemetry for structured request observations,
validated correlation and W3C propagation. The command opts in with
CIRRUS_OBSERVABILITY_ENABLED=true, for synthetic data only.
Keystone authorization remains separate. See the
[runbook](../../docs/operations/observability.md).
