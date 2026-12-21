# S02-19 integration checkpoint 1 runner

Issue #37 (S02-19); R5 provides the broker run and the joint runner. The checkpoint itself
needs the attendance upload endpoint (R3), the Swift adapter and endpoint (R2) and a runnable
recognition worker (R4). See the [workplan on #37](https://github.com/nine11-tech/CIRRUS/issues/37).

```sh
python3 -m venv .venv
.venv/bin/python -m pip install --require-hashes -r tests/contracts/requirements.lock -r tests/kafka/requirements.lock
sudo make checkpoint1 PYTHON="$PWD/.venv/bin/python"          # rehearsal, stand-in object store
sudo make checkpoint1-swift PYTHON="$PWD/.venv/bin/python"    # rehearsal, pinned Swift container
sudo make checkpoint1-real PYTHON="$PWD/.venv/bin/python"     # rehearsal, real #160 uploader and worker (see below)
sudo make checkpoint1-devstack PYTHON="$PWD/.venv/bin/python" CREDENTIALS=/root/s0219-delivery  # evidence run (phase C, see below)
sudo "$PWD/.venv/bin/python" -I -S -B tests/integration/checkpoint1_launch.py --config FILE  # another configuration
```

Docker is required for the broker (and the Swift container). The runner needs root on Linux
(sudo, or a container): it runs each service under its own UID. Do not pass your own `PATH`
through sudo; name the interpreter (`PYTHON=`) instead.

**Host change on a shared machine.** The service UIDs must reach the checkout and the Python
environment, so every folder above them needs traverse permission for others, for example
`chmod o+x "$HOME"` when the checkout is in a home folder. This lets any local account enter
(not list) that folder: on the shared powerful PC, agree it with the machine's owner, or keep
the checkout outside the home folder. CI does this on its throwaway runner.

**What runs as root.** Only the runner itself: it creates the service UIDs and folders, starts
the broker and Swift containers and the services, and cleans up. As root it runs only code
that no other account can change, and refuses to start otherwise:
- The trusted accounts are root and the account that ran sudo (`SUDO_UID`). The checkout must
  belong to one of them.
- Root starts `tests/integration/checkpoint1_launch.py` with `-I -S`: no `PYTHONPATH`, no user
  site, no site-packages processing, so no `.pth` file, `sitecustomize` or `usercustomize`
  runs. The launcher checks the interpreter and itself, then installs an import guard that
  checks every module before it executes: its source or extension, its cached bytecode, and
  for an extension the whole package and the libraries shipped beside it (`*.libs`). Each file
  and every folder above it must belong to a trusted account and be writable by no one else
  (a sticky folder such as `/tmp` is allowed). The runner refuses to run as root without the
  guard. Only then are the interpreter's own site-packages added (without `.pth` processing).
- `PATH` is reset to `/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin`, and
  `docker`, `openssl`, `git` and `prlimit` found there must be owned by root, as must every
  folder above them, with no group or other write permission.
- `git`, which reads the checkout's own configuration (hooks, filters), runs as the invoking
  account.
- The `reference_probe` and `reference_cleanup` commands run under a run-unique UID of their
  own, with no supplementary groups and no storage credential, never as root.
- The record's folder must belong to a trusted account and be writable by no one else.

The launcher's own file is executed before it can check itself: keep the checkout writable by
its owner only.

The record is written to `.local/s02-19/checkpoint1-<UTC time>.json` (ignored by Git), or to
`--record FILE`.

## What one run does

1. **Preflight.** The configuration is checked. An evidence run (`"evidence": true`) refuses
   stand-in services, generated identities and rehearsal storage (the stand-in object store
   and the throwaway Swift container). It also needs a
   clean, identifiable commit.
2. **Broker.** A throwaway single-node broker starts from the pinned image, using the S02-11
   helper `scripts/kafka/broker_check.py`. The catalogue topics are created with
   auto-create off, and a topic that already holds records stops the run. The broker is
   removed afterwards. Topic names stay the catalogue names, so isolation comes from a fresh
   broker for every run: a run can never write to a shared broker.
3. **Storage.** With `"kind": "saio"`, a throwaway Swift all-in-one container starts from
   the pinned image (`images.swift-saio`). For the run, the runner generates:
   - a random 32-hex account, so storage URLs have the `/v1/AUTH_<project_id>` shape the
     #135 reader checks;
   - three tempauth users, replacing the image's default test users (see Identities below);
   - a CA and a server certificate for `127.0.0.1`, so the Swift proxy serves HTTPS only.
     The CA key is deleted as soon as it has signed, and clients verify the CA and hostname.

   The proxy configuration (which holds every key of the run) and the TLS files stay in a
   root-only folder. The runner then creates the container as the cleanup identity, with
   reads for the reader and uploader and object writes for the uploader only. The Swift
   container, the certificates and the users are removed afterwards.
4. **Services.** The configured processes start in order, and the runner waits for each
   `ready_url`. Each process runs under **its own run-unique UID and GID**, with no
   supplementary groups, umask 077, its own process group, and a limit of 512 processes and
   threads for its UID (`prlimit --nproc`), so a fork loop cannot exhaust the host. No account
   or group may already have the UID/GID, and no process may already run under it. Its folder
   (`services/<name>`, mode 0700, owned by that UID) holds only its own files, each mode 0400.
   The runner checks the isolation as each UID, once before any service starts and again once
   they run: every other service's folder, files and `/proc/<pid>/environ`, the runner's own
   files (logs, Swift configuration), and the Docker and containerd sockets (which would make
   a service root on the host) must be out of reach, and its own credential readable. Any
   failure stops the run. Each process gets:
   - `KAFKA_BOOTSTRAP_SERVERS`: the throwaway broker, and the only way it is given;
   - `CIRRUS_SWIFT_CREDENTIAL_FILE`: the path of a file readable only by that service's UID,
     holding **only that service's** storage identity (its `swift_identity`), as
     `{"auth_type": "v1tempauth", "auth_url", "user", "key"}`. The cleanup identity is never
     written to disk: only the runner holds it;
   - `CIRRUS_SWIFT_PROJECT_ID`, `CIRRUS_SWIFT_STORAGE_URL` and `CIRRUS_SWIFT_CA_FILE`: the
     account, its HTTPS storage URL and the service's own copy of the CA certificate (empty
     for the system store), the same inputs the #135 reader takes;
   - `HOME` and `CIRRUS_SERVICE_DIR`: its own folder;
   - `CIRRUS_CHECKPOINT_BINDING`: the run-unique synthetic binding (`session_id`,
     `module_id`, `snapshot_id`, `roster_version`);
   - for stand-ins, `CIRRUS_CHECKPOINT_BEARER_SHA256`: the hash the uploader stand-in checks
     the upload's bearer against (no service receives the bearer itself), and
     `CIRRUS_STANDIN_REFERENCES`: the uploader's reference-row file. It lies in
     `services/reference-store` (owned by the uploader's UID, group the reference probe's GID,
     mode 2750), so the probe can read it back and no other service can; the isolation check
     covers it.

   The runner's Swift client never follows a redirect. Before it sends a token, it checks that
   the storage URL Swift returned has the same scheme, host and port as the authenticated
   endpoint and lies under `/v1/`. It requires HTTPS, except on a literal loopback address
   (`127.0.0.1` or `::1`, never a name such as `localhost`; the stand-in object store). The
   upload request does not follow redirects either.
5. **Upload.** One generated 16×16 PNG, with no faces and no real person, is sent to
   `POST /sessions/{session_id}/photos` as in the S01-08 contract: bearer token,
   `X-Correlation-ID`, `Idempotency-Key`, and a multipart `file`.
6. **Evidence**, from this run only:

   | Check | Pass condition |
   | --- | --- |
   | upload | HTTP 201 with exactly the contract body; state `stored`; the same session and correlation ID |
   | kafka | exactly one `photo.stored`, keyed by the photo ID, passing the S02-11 consumer check, with the upload's correlation ID, binding and the MD5 ETag of the bytes, and no bytes; exactly one `recognition.completed` with the same correlation ID and session/snapshot/roster binding; an empty DLQ |
   | offsets | the `photo.stored` consumer group has committed every partition to its end |
   | storage | the object named by `photo.stored` exists; its ETag is the MD5 of the upload; the reader identity reads back the same bytes; an anonymous read returns 401 or 403 |
   | references | exactly one reference row for the photo, holding the same container, object ID and ETag, and no copy of the bytes (raw, hex or base64) anywhere in the session's rows |

7. **Cleanup** always runs. Each resource is registered for removal as soon as it is acquired:
   the broker and Swift containers under a name chosen before they start, each service right
   after it is launched. The steps run in reverse order, each on its own, and each is checked
   afterwards: a container must be gone (a Docker error counts as a failure, not as removed),
   and no process may remain under a run UID. A service gets SIGTERM through its process
   group; then everything still running under its UID is killed with `kill(-1, SIGKILL)` sent
   from that UID, which reaches every process of the UID in one pass (a child that started
   its own session or keeps forking included), and `/proc` is checked until none is left. A
   final step does the same for every run UID, the reference probe's included. After that,
   anything a run UID left in `/tmp`, `/var/tmp` or `/dev/shm` is removed (links are never
   followed) and the folders are checked again. A step that raises or leaves its
   resource behind is recorded as `FAILED` and fails the run, and the other steps still run.
   The steps remove the synthetic object and the session's reference rows
   (`reference_cleanup`), stop the services, remove the Swift container and the broker, and
   delete the run folder.

   The cleanup identity deletes only the run's own object: a `photo.stored` reference outside
   the configured container is a failed check and is never read or deleted, and right before
   the delete the object must still hold the run's synthetic photo (its ETag is the MD5 of
   the run-unique bytes). Object names are immutable (create-only uploads, #148), so that
   check cannot be raced into deleting another object. The object must be gone afterwards.
8. **Record.** A sanitized JSON record holds the UTC times, commit SHA and dirty flag, host,
   Kafka image, storage kind, image and whether it was HTTPS, binding, correlation ID, photo SHA-256 and size, event IDs, object
   reference, each check and cleanup result, and PASS/FAIL. It holds no identities and no
   image bytes.

   Diagnostics pass through a redactor that holds every key and token of the run (raw,
   JSON-escaped, base64 and hex) and also removes token-shaped values (Swift tempauth tokens,
   Keystone Fernet tokens), auth headers (including Keystone's `X-Subject-Token`) and
   `secret`, `password` or `key` values in JSON or key=value form. This covers problems,
   exception messages and the service log tails printed on failure; a log tail is redacted
   before it is cut, and the part of the read window where a secret could be cut in half is
   dropped first. In
   the record, every string (keys included, every check and cleanup result) is redacted, not
   only the problems. If the record held a secret, the run fails and says so; if any secret or
   token shape would survive redaction, only a bare failure with no diagnostics is written. A
   failed command is reported by its program name and exit status only, never its arguments
   or output. No secret may appear on a command line. Service logs are root-only. The record
   file is created new (mode 0600, never written through a link at its path), then renamed
   into place, and given to the account that ran sudo along with any folder created for it.

## Configuration

`tests/integration/checkpoint1.standins.json` (stand-in object store) and
`tests/integration/checkpoint1.saio.json` (pinned Swift) are the rehearsals. A real
configuration has the same keys:

| Key | Meaning |
| --- | --- |
| `evidence` | `true` only for the joint run on the powerful PC |
| `identities` | `generate`: the runner creates them for the run (rehearsals only). `external` (DevStack only, and DevStack requires it): one Keystone application-credential file per role, delivered outside GitHub and given with `--credentials DIR` |
| `ports` | names that get a free local port, used as `{port_<name>}` |
| `services` | `name`, `command`, optional `env`, `ready_url`, and `swift_identity`: the one storage identity the service may read (`uploader` for the uploader, `reader` for the worker; `users` only for the stand-in object store, which is the auth server). The `uploader` also has `base_url` |
| `storage` | `kind` (`standin`: the stand-in object store, which needs an `objectstore` service and `auth_url`; `saio`: the pinned Swift container; `devstack`: the real DevStack Swift behind Keystone, which also needs `roles`, the Keystone role of `uploader`, `reader` and `cleanup`, and `enforcement`: `access_rules` (required for evidence) or `acl`), and the `container` the uploader writes to. The runner reads, checks and deletes the object through the Swift API: Swift v1 auth for the rehearsals, Keystone application credentials for DevStack |
| `reference_probe` | a command; the runner appends the session ID. It prints a JSON list of rows normalized to `photo_id`, `session_id`, `container`, `object_id`, `etag` (plus any other columns) |
| `reference_cleanup` | optional command; the runner appends the session ID |
| `database` | optional `{"kind": "postgres"}`: the runner starts the pinned PostgreSQL image (`infrastructure/versions.toml`) on a loopback port, applies `database/migrate.py`, creates the uploader and reference roles and seeds the run's session. The uploader and the reference probe each get a DSN file (`CIRRUS_DATABASE_DSN_FILE`, mode 0400, their UID). The container is removed at cleanup |
| per service `private_copy` | `{"CIRRUS_NAME": "folder"}`: a read-only copy of a folder of regular files (no links, at most 256 MiB) into the service's own folder, named by that variable; used for the worker's model cache |

Placeholders: `{python}`, `{root}`, `{run_dir}`, `{bootstrap}`, `{port_<name>}`, `{swift_account}`, `{container}`.

## Identities

Rehearsal and acceptance use separate providers, which are never converted into each other.

| Role | Rehearsal (`saio`, `standin`) | Acceptance (phase C) | Used by |
| --- | --- | --- | --- |
| `uploader` | tempauth user; object writes through the container write ACL, reads its own write back | Keystone application credential with only `cirrus-swift-uploader` | the uploader |
| `reader` | tempauth user; reads through the container read ACL | Keystone application credential with only `cirrus-swift-reader` | the worker and the runner's storage probe |
| `cleanup` | tempauth account admin: creates the container, deletes the run's object | Keystone application credential with only the configured cleanup role (proposed `cirrus-swift-cleanup`, owner to be confirmed, #148) | the runner only |
| `teacher` | the run's random bearer, checked by the checkpoint-only stand-in | Keystone application credential of the synthetic teacher; its token is the upload's bearer | the runner's upload |

The runner's storage probe and cleanup use their own minimal client
(`tests/integration/checkpoint1_swift.py`), not the storage adapter the checkpoint checks.
Note that a Swift write ACL also allows `DELETE`, so the uploader can remove objects in its
container. Anonymous requests get 401.

## What the real pieces need to provide

- **Uploader (R3):** a launch command and a readiness URL. It reads `KAFKA_BOOTSTRAP_SERVERS`
  and its storage credential, and serves `POST /sessions/{session_id}/photos` as in the
  contract. With `database`, the runner seeds the run's synthetic session from
  `CIRRUS_CHECKPOINT_BINDING` and reads the references itself (`checkpoint1_postgres.py`).
- **Worker (R4):** a launch command. It reads `KAFKA_BOOTSTRAP_SERVERS` and its reader
  credential, and commits a `photo.stored` offset only after its output is confirmed.
- **Swift (R2):** the adapter's configuration (auth URL, the container, the object-name
  rule) and the reader/owner credentials for the probe and cleanup, delivered outside
  GitHub.

## Phases

| Phase | Status | Work |
| --- | --- | --- |
| A | done | The runner, tested with stand-in processes |
| B | done | The pinned Swift container over HTTPS with a per-run CA, the Swift API probe, one storage identity per service, and (`checkpoint1-real`) the real #160 uploader and worker with a throwaway PostgreSQL |
| C | runner ready, run open | Keystone application-credential intake (`identities: external`), the HTTPS and access-rule preflight (#148) and `checkpoint1-devstack`, tested against a fake Keystone and Swift; the `"evidence": true` joint run waits for the HTTPS endpoint, the credentials and the uploader's Keystone token validator |

## DevStack evidence run (phase C)

`sudo make checkpoint1-devstack CREDENTIALS=DIR VALIDATOR=DIR`
(`tests/integration/checkpoint1.devstack.json`) runs the real #160 uploader and worker against
DevStack Swift behind Keystone, with the uploader's real Keystone token validator (#168). The
committed configuration refuses to load until its placeholder holds the reviewed value:
`keystone_validator.service_project_id`, the validation credential's project. `teacher.role`
must be exactly `teacher`, the role the synthetic teacher group holds on the CIRRUS project
(#37, 20 Dec decision). It also refuses
`CIRRUS_SAIO_REHEARSAL`, the checkpoint-only bearer check, and any service setting of the
variables the runner gives the uploader itself (`CIRRUS_ATTENDANCE_AUTH_FACTORY`,
`CIRRUS_KEYSTONE_*`, `CIRRUS_ATTENDANCE_MODULE_SCOPES_FILE`).

**Teacher identity and module scope** (#37, 19 Dec decision). The synthetic teacher is a
Keystone user who logs in with the password method, like a human. An application-credential
token is a service identity and is never accepted as a human teacher, by the runner or by the
uploader's validator. The teacher's grant is Keystone group membership and a project-scoped
role assignment; the configuration only maps the run's module (`synthetic-module`) to the role
to require. For this checkpoint the module's project is the delivered `project_id`, because
the uploader authorizes a session's module in the project it is configured with
(`CIRRUS_ATTENDANCE_PROJECT_ID`). A module in a Keystone project of its own needs an uploader
change first.

**The delivered folder** (R2, outside GitHub, never committed), mode 0700, owned by root or the
account that runs sudo, holding exactly these files, each a regular file with one link, mode
0400 or 0600, owned like the folder:

| File | Content |
| --- | --- |
| `endpoint.json` | `auth_url` (HTTPS, path `/v3` or `/identity/v3`), `storage_url` (HTTPS, path `/v1/AUTH_<project_id>` or, behind DevStack's Apache mount, `/swift/v1/AUTH_<project_id>`), `project_id` (32 hex), `plain_http`: 1 to 8 distinct `http://` URLs whose connection must be refused. Each is on the `auth_url` or `storage_url` host (every such host probed at least once), approved HTTP port 80 only (implicit or explicit), at the root or an API path (the `auth_url` path, the storage API root such as `/swift/v1`, or the account path) |
| `ca.pem` | the CA certificate(s) that verify both endpoints; never a key |
| `uploader.json`, `reader.json`, `cleanup.json` | one application credential each: exactly `auth_type: v3applicationcredential`, `auth_url` (the same as in `endpoint.json`), `application_credential_id`, `application_credential_secret`; no ID or secret is reused |
| `teacher.json` | the synthetic teacher's password login: exactly `auth_type: v3password`, `auth_url` (the same as in `endpoint.json`), `user_id` (32 hex), `user_secret`; a run-window secret, removed after the run |

**The validator folder** (also outside GitHub), checked the same way, holding exactly
`validator.json`: the application credential of the uploader's token validator, in the same
shape as `uploader.json`, with an ID and secret used nowhere else. It is kept out of the
credentials folder, which holds exactly the six files above. Its credential is scoped to the
service project in `keystone_validator.service_project_id` and carries exactly the `service`
role, which Keystone's default policy requires to validate another identity's token with
`GET /v3/auth/tokens` (`HEAD` is never used); where Keystone applies access rules to its own
API, its read-only access rules cover `GET /v3/auth/tokens`,
`GET /v3/users/{subject}/groups` and
`GET /v3/projects/{project}/groups/{group}/roles` for the synthetic scope.

The services get their own credential file and a copy of the CA. The uploader alone also gets,
as its own 0400 files, the validation credential and the module-to-project map
(`{"synthetic-module": {"project_id", "required_role"}}`, the shape of #168's
`ModuleMapping`), with `CIRRUS_ATTENDANCE_AUTH_FACTORY`,
`CIRRUS_KEYSTONE_VALIDATION_CREDENTIAL_FILE`, `CIRRUS_KEYSTONE_CA_FILE`,
`CIRRUS_KEYSTONE_SERVICE_PROJECT_ID` and `CIRRUS_ATTENDANCE_MODULE_SCOPES_FILE`. The map names
the role to require; the grant itself stays in Keystone. The runner never prints or records a
secret, a token, a host or an ID.

**Prerequisites on DevStack (#148)**, for `"enforcement": "access_rules"`, which the evidence
run requires:

- **Access rules per credential.** Container ACLs alone cannot do it: a Swift write ACL
  allows PUT and DELETE together, so the uploader could delete, and the cleanup credential
  could not delete without also being able to write. Each application credential is created
  with these access rules (`openstack application credential create --access-rules`), with
  `<project_id>` and the container from `endpoint.json` and the configuration:

  | Credential | `service` | `method` | `path` |
  | --- | --- | --- | --- |
  | `uploader` | `object-store` | `PUT`, `GET`, `HEAD` | `/v1/AUTH_<project_id>/cirrus-photos/**` |
  | `reader` | `object-store` | `GET`, `HEAD` | `/v1/AUTH_<project_id>/cirrus-photos/**` |
  | `cleanup` | `object-store` | `HEAD`, `DELETE` | `/v1/AUTH_<project_id>/cirrus-photos/**` |

  One rule per method, for example
  `[{"service": "object-store", "method": "PUT", "path": "/v1/AUTH_<project_id>/cirrus-photos/**"}, ...]`.
  The rule paths are the paths Swift itself sees. Behind DevStack's Apache `/swift` mount that
  is expected to be `/v1/AUTH_...` without the prefix; the access matrix in the preflight
  shows on the live host whether the rules match.
  The teacher (a password login) and the validation credential get no Swift access.
  The `teacher` role must not appear in Swift `operator_roles` or imply an operator role.
  Preflight verifies that the teacher token is refused at the Swift account.
- **`service_type = object-store`** in the `[keystone_authtoken]` section of Swift's proxy
  configuration. Without it keystonemiddleware cannot match access rules, and every request
  made with a credential that has rules is refused.
- **A private CA.** The certificate of both endpoints is issued by a private CIRRUS CA,
  delivered as `ca.pem`. Keep that CA out of the system trust store on the PC; give it to the
  `openstack` CLI with `OS_CACERT` instead. If the system store trusts it, or the certificate
  is publicly trusted, the "refused without the delivered CA" check fails.

`"enforcement": "acl"` (container ACLs only) is accepted for a trial run, not for evidence:
the uploader DELETE and the cleanup PUT are then allowed and recorded under `known_gaps`.

**Preflight**, before any service starts (any failure stops the run, after cleanup):

1. every `plain_http` URL refuses the TCP connection (nothing listens there). Each outcome is
   recorded in `plain_http_outcomes`: `refused`, `answered HTTP <status>`, `timeout`,
   `name not resolved` or `unreachable`. Only `refused` passes. A route-level denial such as
   `answered HTTP 403` means a plain-HTTP listener received the request, so it fails, and a
   timeout or a DNS failure is never read as a refusal. Before the run, the host must stop
   listening on plain HTTP at the Keystone and Swift addresses and ports in `plain_http`
   (for example, no port 80 virtual host on that address). Accepting a 403 instead would
   need an explicit decision recorded on #37 and a change to this check. The runner's
   HTTP and HTTPS checks connect directly and ignore `http_proxy`, `https_proxy` and the
   other proxy settings, so a client-side proxy can never answer or refuse in place of the
   endpoint;
2. Keystone `/v3` answers 200 over HTTPS verified with the delivered CA, with only `https`
   links; for both endpoints the TLS handshake succeeds with the delivered CA and fails with
   the system store alone and under a name outside the certificate;
3. each role's token is scoped to `project_id`, issued for `application_credential` and
   carries exactly its configured role; the storage URL always comes from `endpoint.json`,
   never from the token's catalog;
4. the access matrix on two throwaway objects in the configured container: uploader PUT 201;
   reader GET 200 with the same bytes; anonymous GET 401; reader PUT and DELETE refused;
   cleanup PUT refused; every role refused on another container (404 would mean account-wide
   access and fails); uploader DELETE refused; cleanup DELETE, then both objects gone. A
   refusal is 401 or 403, and the code alone does not say why: an expired or invalid token
   also gets 401. So each refusal is followed by a control, an allowed HEAD of the probe
   object with the same credential and the same token, with no new login in between (the
   matrix never re-authenticates); if the control is not 200, the refusal is not evidence and
   the run fails. The objects are removed and checked at cleanup;
5. the teacher logs in with the password method: the token is issued for `password` alone (no
   application credential), for the delivered `user_id`, scoped to the module's project, and
   carries the literal `teacher` role (the config requires `teacher.role == "teacher"`);
   the teacher token must receive 401/403 on HEAD of the Swift account;
6. the validation credential: its token is scoped to `service_project_id`, issued for
   `application_credential` and carries exactly `service`; `GET /v3/auth/tokens` with it
   validates the teacher's token (200, the same user, `password`, the module's project), which
   shows the deployed `identity:validate_token` policy allows it; and with that token Swift
   (`HEAD` of the storage account) and the Keystone user list (`GET /v3/users`) both answer
   401 or 403. The credential must also read the teacher group membership and the
   group roles on the exact CIRRUS project, with a current `teacher` assignment.
   Missing assignments, denied reads or incomplete collections fail preflight.

The record's `preflight` holds these results (`access_matrix`, the status codes as they came;
`controls`, each refusal's control status; `known_gaps`; `teacher`; `validator`, with
`validates_teacher`, `swift_refused` and `user_list_refused` as status codes), without hosts or
IDs. It does not name the cause of a refusal. The fake cloud in
`tests/test_checkpoint1_devstack.py` applies `ACCESS_RULES`, the password login and the
validation policy itself, so the offline tests prove the runner's logic, not Keystone's
middleware or policy: that is shown only by the live DevStack run (#37, #148). The offline
tests also do not start #168's validator; the uploader loads it only in the live run.

## Rehearsal with the real services

`sudo make checkpoint1-real` (`tests/integration/checkpoint1.saio-real.json`) runs the #160
attendance uploader (`python -m services.attendance`) and recognition consumer
(`python -m services.recognition.consumer`) against the pinned Swift container (TempAuth,
`CIRRUS_SAIO_REHEARSAL=1`) and a throwaway pinned PostgreSQL. Its record says "SAIO
rehearsal with the real services: NOT S02-19 evidence". It needs, in the named interpreter:

```sh
.venv/bin/python -m pip install --require-hashes -r services/attendance/requirements.lock
.venv/bin/python -m pip install --require-hashes -r services/recognition/experiments/requirements.lock
```

plus `libpq5` on the host and the verified model cache in `.local/s01-04-models` (see the
[CPU baseline](recognition-baseline.md)); the worker gets a private read-only copy of it.

- **PostgreSQL:** the pinned image on `127.0.0.1` only. The superuser password reaches Docker
  through a root-only `--env-file`; role passwords go to `psql` on stdin. The repository's
  migrations run through `database/migrate.py`. `s0219_uploader` may read the session,
  roster snapshot and finalization rows and write upload requests, object references, the
  outbox and the session revision; it cannot delete, read roster names or touch `students`.
  `s0219_reference` may only read `attendance.photo_objects`.
- **Bearer check:** `tests/integration/checkpoint1_identity.py` is the uploader's
  `CIRRUS_ATTENDANCE_AUTH_FACTORY`. It accepts only the run's bearer (by its SHA-256, compared
  in constant time) as one synthetic teacher with `attendance.upload` on the run's module, and
  refuses to load without `CIRRUS_SAIO_REHEARSAL=1` or with the uploader bound anywhere but
  `127.0.0.1`/`::1`. It is not Keystone validation: **never set it as the auth factory of a
  real deployment**; the live run (phase C) uses real Keystone token validation instead.
- **Photo:** the faceless 16×16 PNG, so the expected job outcome is `incomplete`; the record
  lists it under `recognition_outcomes`.

## Stand-ins

`tests/integration/checkpoint1_standins.py` holds **test stand-ins**, run as separate
processes:

- **object store:** Swift-shaped HTTP with v1 auth, container read and write ACLs, an
  account admin, MD5 ETags, and 401 without a token. It is used only with
  `"kind": "standin"`, over plain HTTP on loopback;
- **uploader:** the contract endpoint around the S02-14 upload stand-in, with references
  kept in a JSON-lines file instead of PostgreSQL;
- **worker:** the S02-12 `RecognitionWorker` and `process_message` in a consumer loop, with
  a stub recognizer.

The uploader and worker stand-ins reach storage only through the Swift API, so the same
stand-ins run against the stand-in object store and the pinned Swift container.

They exist so the runner is tested before the real pieces land. A stand-in record says
"stand-in rehearsal: NOT S02-19 evidence", and an evidence configuration refuses them.

## Limits

- The pinned Swift container is real Swift with tempauth, not DevStack Swift with Keystone.
  The DevStack path (`checkpoint1-devstack`) is tested only against a fake Keystone and Swift
  until the live run. `checkpoint1-real` exercises the real uploader, PostgreSQL and recognition consumer, but its
  bearer check is a checkpoint-only stand-in for Keystone token validation.
  S02-19's acceptance criteria stay open until the joint run with `"evidence": true` passes
  and its record is attached to #37.
- The runner checks one upload. Retries, duplicates and failure paths are covered by S02-14,
  S03-05 and S04-03.

### Live authorization prerequisite and credential cleanup

The DevStack config requires exactly `services.auth.keystone:attendance_validator`, the
factory from #168; any other factory is refused. That factory has no grant resolver, so on its
own it authorizes no upload: the preflight passes and the upload is refused with 403. The live
run therefore needs #169, which adds the Keystone group resolver and changes the required
factory to `services.auth.keystone:live_attendance_validator`. The configured teacher role is exactly
`teacher`. The auth endpoint path must be `/v3` or `/identity/v3`, matching the
validator. The preflight's grant checks only read. A network or TLS failure is recorded as
status 0 and fails the preflight; no error text is recorded.

For each application credential (uploader, reader, cleanup and validator), the
host setup must record `unrestricted: false` and `expires_at` shortly after the
approved run window. Deliver secrets only via the protected channel. After the
run, revoke all four credentials and disable/remove the synthetic teacher's
run-window password; attach sanitized confirmation to #37. Local file cleanup
alone does not revoke an issued Keystone credential. The runner cannot verify
credential metadata with its intentionally restricted validation identity, so
issuance and revocation evidence remain host-side requirements.


### Final stacked factory

After #169, the Phase C config requires exactly
`services.auth.keystone:live_attendance_validator`. The baseline
`attendance_validator` from #168 is refused for this run because it has no live
grant resolver. The merged runner preserves #167's safe optional `/swift`
mount, HTTP probe URL binding and distinct outcome classifications. HTTP 403
remains `answered HTTP 403` and fails the strict no-plaintext-listener gate;
it is never represented as a transport refusal. No route-denial exception is
introduced here.


For the current DevStack checkpoint, port 80 is the approved HTTP frontend.
`plain_http` entries on other ports (including closed port 1, 5000 or 8080) are
rejected at credential intake before probing. A refused unrelated port cannot
satisfy the evidence gate. If a future deployment exposes another plaintext
frontend, extend the approved policy and tests through review; do not substitute
an unused port. This check covers the approved frontends, not arbitrary origin
listeners; host isolation and the Swift access matrix remain separate gates.
