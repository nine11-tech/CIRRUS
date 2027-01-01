# Swift worker handoff for S02-19

R2 supplies storage; R3 owns the upload HTTP/attendance/PostgreSQL/outbox path;
R4 owns the runnable recognition consumer; R5 owns the checkpoint runner. This
handoff documents the shared storage adapter used by the worker. It does not
itself approve a deployment or establish Sprint 3 acceptance.

## Runtime construction

The service uses the shared `SwiftObjectAdapter`, not a parallel worker-only
Swift client. This is the same construction path used by the service runtime:

```python
from infrastructure.swift.http_adapter import SwiftObjectAdapter
from services.recognition.worker import RecognitionWorker

storage = SwiftObjectAdapter.from_credential_file(
    credential_file,
    actor="recognition-worker",
    project_id=approved_project_id,
    storage_url=approved_https_swift_account_url,
    container=approved_photo_container,
    max_photo_bytes=approved_photo_limit,
    cafile=trusted_ca_file,
)
worker = RecognitionWorker(storage=storage, recognize=recognize)
```

The consumer must allow fatal credential/authentication failures to terminate
the process, without publishing a DLQ/result or committing the source offset.
Transport failures remain retryable by the worker. No password, anonymous, or
certificate-verification fallback is permitted. Authentication is lazy: the
credential and endpoint are validated while constructing the adapter, while
Keystone token acquisition occurs on the first storage request.

| Input | Contract |
| --- | --- |
| `credential_file` | Private JSON file delivered outside Git/GitHub; owned by the runtime UID, mode 0400 or 0600, single-link regular file, maximum 16 KiB; final symlinks refused. Use a mode-0700 trusted parent directory. |
| `project_id` | Explicit expected project, 32 lowercase hexadecimal characters; obtain privately from the intended project-scoped operator session. Never infer it from an event. |
| `storage_url` | Approved HTTPS account endpoint with path `/v1/AUTH_<project_id>` or `/swift/v1/AUTH_<project_id>`; no userinfo, query or fragment. Do not accept storage URLs from Kafka. |
| `container` | Explicit configured container, normally `cirrus-photos`; references are not allowed to select a different container implicitly. |
| `max_photo_bytes` | Required positive integer, identical to the approved uploader limit. No default is supplied. |
| `cafile` | Trusted CA PEM file; `None` means the system trust store, never certificate-verification bypass. Private study CAs need an explicit trusted bundle. |

The credential JSON has exactly these fields:

| Field | Value source |
| --- | --- |
| `auth_type` | Literal `v3applicationcredential` |
| `auth_url` | Approved HTTPS Keystone v3 URL, ending `/v3` |
| `application_credential_id` | ID delivered through the protected owner handoff |
| `application_credential_secret` | One-time secret delivered through the protected owner handoff; never log it |

The shared adapter requires the application-credential auth method and expected
project and role. A storage HTTP 401 clears the cached token, re-authenticates
once with the same application credential, and retries the request once. A
second 401 is fatal; any storage HTTP 403 is immediately fatal. A Keystone
401/403 is fatal, and so is a token whose project, role or method does not match
or whose body cannot be parsed: the cached token is cleared. A Keystone reply
that is not 200/201, or has no `X-Subject-Token`, stays retryable. Fatal auth
failures escape message processing without a result, DLQ publish, receipt or
source-offset commit. Transient transport errors are retryable. The consumer
converts `ServiceAuthenticationRequired` to exit code 2 and closes the Kafka
consumer, so the failed adapter is not reused in that process; the supervisor
must restart it only after the credential/policy issue is resolved.

## Object and server-side policy

`worker.storage.resolve(ref)` accepts exactly `container`, `object_id`, and
`etag`. Object IDs match `[A-Za-z0-9][A-Za-z0-9_-]{0,63}`: 1–64 ASCII
characters, starting alphanumeric, with no slash or traversal components. The
ETag is 32 lowercase hexadecimal characters. The worker verifies fetched bytes
against that ETag before recognition. The configured adapter is restricted to
its configured container and has no upload/delete operation. Its local actor
guard refuses upload and upload-reconciliation calls for
`recognition-worker`; server-side role/access rules remain necessary.

The synthetic `cirrus-swift-reader` role is a desired deployment policy, not a
built-in Swift role. Creating a role with that name does not make it read-only.
The owner must delegate an appropriate project role and configure private
container read ACLs and application-credential access rules. Do not add a
dedicated reader to Swift's `operator_roles`, which can permit writes. Keep
reader, uploader, and cleanup credentials separate and scoped to their actual
operations.

The captured-response validator and unit tests validate the contract only.
Issue #43's recorded live allow/deny traces remain required to prove deployed
authorization. The SAIO rehearsal uses tempauth, not Keystone application
credentials, and is not a substitute for live DevStack evidence. The
[21 December checkpoint](https://github.com/nine11-tech/CIRRUS/issues/37#issuecomment-7916655218)
records a real DevStack Swift/Keystone integration run; it does not establish
the separate cross-project denial or release credential delivery required here.
