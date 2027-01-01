# Least-privilege Swift service access

Service-to-Swift access uses a Keystone application credential created while
scoped to the CIRRUS project, with only the service role it needs. The
OpenStackSDK supports the `v3applicationcredential` auth type and application
credential ID/secret fields; Keystone application credentials can delegate a
subset of the user's project roles. [OpenStackSDK configuration](https://docs.openstack.org/openstacksdk/latest/user/config/configuration.html),
[Keystone application credentials](https://docs.openstack.org/keystone/2026.2/user/application_credentials.html).

Keep the application credential secret in a runtime secret store and inject it
only when the service starts. Do not place the secret, token, password, or raw
HTTP authorization headers in source control, test fixtures, Terraform variables,
logs, or this evidence. The tested service role is `cirrus-swift-reader`: object
GET in its own project is allowed; object writes and cross-project reads are
denied. Swift containers must remain private, and unauthenticated GET must fail.
[Swift container ACL semantics](https://docs.openstack.org/swift/2026.2/overview_acl.html).

## Offline response-trace tests

```sh
python3 -B scripts/checks/least_privilege.py
python3 -m unittest tests.test_least_privilege -v
```

The fixtures contain only synthetic IDs and status metadata. They require a
successful scoped read, deny a write and cross-project read, and reject an
anonymous GET success. The checker rejects password-based profiles, admin roles,
missing secret-store references, raw credential fields, token material, and
incomplete or duplicated response cases. These checks validate the policy
contract, not a live Swift deployment. Record real Keystone/Swift outcomes under
the powerful-host integration task only after a real application credential has
been created and secured.

## Runtime credential file boundary

The production adapter's `_credential` loader reads a JSON runtime file before
authentication. It requires a regular, single-linked file owned by the service
account, mode `0400` or `0600`, at most 16 KiB, without following a final symlink.
The Keystone provider then validates the credential fields and HTTPS v3 URL.
Never print credential values; use a protected parent directory and trusted CA bundle.
The runtime path is `services.recognition.runtime.build`, which constructs the
same `SwiftObjectAdapter.from_credential_file` used by the uploader, with
`actor="recognition-worker"`. The shared factory selects the exact
`cirrus-swift-reader` role and checks the expected project. `RecognitionWorker`
receives this adapter through its existing storage interface; do not maintain a
second reader implementation with different failure or retry semantics.
Password/HTTP profiles fail before any network call. TLS uses the trusted CA
bundle, hostname verification and TLS 1.2+, and credential-bearing redirects are
refused.

The recognition-worker adapter is read-only at its method boundary: `fetch` is
allowed, while `upload` and upload-reconciliation `inspect` fail locally before
making a request. There is no cleanup/delete method. The attendance-uploader
instance is the only actor allowed to call `upload` or `inspect`; server-side
Keystone access rules must still enforce the same boundary.

The byte limit is an explicit deployment input, not a newly guessed
upload-policy default. A reader instance can fetch only its configured
container, normally `cirrus-photos`; it has no upload/delete operation. A Swift
storage HTTP 401 clears the cached token, re-authenticates once with the same
application credential, and retries the request once. A second storage 401 or
any storage 403 raises the fatal `ServiceAuthenticationRequired` error,
deliberately outside `SwiftAdapterError`. A 401/403 from Keystone while
acquiring the application credential is also fatal. So is a Keystone token whose
project, role or method does not match, or whose body cannot be parsed: the
cached token is cleared and `ServiceAuthenticationRequired` is raised. A
Keystone reply that is not 200/201, or has no `X-Subject-Token`, stays a
retryable `SwiftTransportError`. The error escapes `handle`/`process_message`
without a result, DLQ publish, receipt or source-offset commit. The runnable
consumer converts it to exit code 2 and closes its Kafka consumer in `finally`;
that process does not reuse the failed adapter. Its supervisor must restart only
after the credential/policy issue is resolved. Do not catch-and-continue or
commit this error. No password or anonymous fallback exists. The injected local
adapter remains for deterministic tests. The scoped-access integration test
exercises the production adapter with the actual worker `process_message`
boundary and synthetic Keystone/Swift responses. It does not prove deployed
service authentication.

## Server-side enforcement and owner handoff

The synthetic `cirrus-swift-reader` role is a desired deployment policy, not a
built-in Swift role. Creating a role with that name does not make it read-only.
The owner must delegate an existing role assignment and configure appropriate
private-container read ACLs, or use an already authorized project role with
strict application-credential access rules. Do not add the dedicated reader to
Swift's `operator_roles`: operator roles can perform writes within the account.

`reader_access_rules(project_id)` generates precisely two object-store rules:
GET and HEAD for `cirrus-photos`, under the exact
`/v1/AUTH_<project_id>/` account. `validate_access_rules` rejects write methods,
other services, other accounts/containers, duplicate rules and broad account
wildcards. These helpers validate the requested capability; they do not install
policy on the server. Create separate credentials for upload, retention deletion
and recognition reads according to their actual operations. The reader is the
first tested service policy and is not a universal credential for all services.

The trailing `/**` can also match a trailing-slash container listing on the
installed middleware; do not describe it as an object-only capability. It
remains confined to GET/HEAD in the project's photo container. Confirm actual
listing behavior when capturing the installed server's live access matrix.

Create the credential from the owner's project-scoped session, with an explicit
subset of roles, a bounded expiry and the generated access rules. Keep
`unrestricted=false`. Save its one-time secret directly into the private runtime
file without displaying it in shared logs. Revoke/replace it through the owner
when expired; an administrator cannot create it on behalf of another owner.

On the Swift proxy verify `authtoken` precedes `keystoneauth`,
`[filter:authtoken] service_type = object-store`, and
`include_service_catalog = True`. Swift documents that the catalog is required
for application-credential access rules; verify middleware support and test the
deny cases on the installed version before relying on them. Keep read and write
ACLs free of anonymous/public grants. Use the approved HTTPS endpoint and
explicit trusted CA bundle for service requests; do not relabel an HTTP catalog
URL as HTTPS or bypass certificate verification.

The live handoff must record a successful read with the intended credential,
same-project write denied, cross-project access denied, and anonymous GET denied.
Use disposable synthetic objects, verify that denied writes created nothing, and
sanitize identifiers before publication. For each credentialed denial, record
a successful read control using the same token: a 401 or 403 denial alone cannot
distinguish a policy denial from invalid authentication. A cross-project 404 can
mean a missing object and is not accepted as denial evidence. The
current fixtures are authored synthetic response records; they were not captured
from the live cloud and cannot prove that these server settings are deployed.

For the private photo container, configure the S02-02 Terraform `read_acl` value as
`cirrus-swift-reader` (the resulting Swift header is
`X-Container-Read: cirrus-swift-reader`), with no public grants or reader write
ACL. Verify this role grant with the deployed Keystone middleware; role creation
alone is insufficient.

`validate_trace(document, live=True)` accepts sanitized captured records with
32-character lowercase hexadecimal project and application-credential IDs.
The cross-project target must be a different valid project ID. Each write and
cross-project denial record must include `same_token_control_status: 200` for
its recorded successful read control; this field is an operator assertion, not
cryptographic proof that the token was the same. The default
remains synthetic-fixture mode. Neither mode authenticates requests or verifies
the provenance of a supplied record: retain capture context separately, without
secrets. A successful schema check is not itself live authorization evidence.

Run captured-record validation with:

```sh
python3 -B scripts/checks/least_privilege.py --live /protected/path/redacted-trace.json
```

Only the minimized case/status summary is printed, not the project IDs or raw
capture. Malformed input exits nonzero without echoing its content.

The reader uses the documented [Keystone authentication API](https://docs.openstack.org/api-ref/identity/v3/)
and [Swift object API](https://docs.openstack.org/api-ref/object-store/).

References: [Keystone 2026.1 application credentials](https://docs.openstack.org/keystone/2026.1/user/application_credentials.html)
and [Swift 2026.1 Keystone authentication](https://docs.openstack.org/swift/2026.1/overview_auth.html).
