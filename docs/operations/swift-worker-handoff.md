# Swift worker handoff for S02-19

R2 supplies storage; R3 owns the upload HTTP/attendance/PostgreSQL/outbox path;
R4 owns the runnable recognition consumer; R5 owns the checkpoint runner.
This handoff documents PR #135's reader interface. It does not approve merging
Sprint 3 work or make that PR a dependency of Sprint 2 acceptance.

## Stable reader construction interface

```python
from services.recognition.worker import RecognitionWorker

worker = RecognitionWorker.from_service_credential(
    credential_file,
    recognize,
    project_id=approved_project_id,
    storage_url=approved_https_swift_account_url,
    max_photo_bytes=approved_upload_limit,
    cafile=trusted_ca_file,
)
```

`recognize` takes image bytes and returns `completed`, `incomplete` or `failed`.
The resulting worker is passed to the existing `process_message` boundary. The
constructor authenticates before returning; a failed startup must not begin
Kafka consumption. This is not a broker consumer daemon or readiness endpoint.
Those launch/readiness responsibilities remain R4-owned.

| Input | Contract |
| --- | --- |
| `credential_file` | Private JSON file delivered outside Git/GitHub; owned by the runtime UID, mode 0600, single-link regular file, maximum 16 KiB; final symlinks refused. Use a mode-0700 trusted parent directory. |
| `project_id` | Explicit expected project, 32 lowercase hexadecimal characters; obtain privately from the intended project-scoped operator session and confirm against the issued reader token. Never infer it from an event. |
| `storage_url` | Approved HTTPS account endpoint ending exactly `/v1/AUTH_<project_id>`; no userinfo, query or fragment. Do not accept storage URLs from Kafka. |
| `max_photo_bytes` | Required positive integer, identical to the approved uploader limit. **No team-approved numeric value has been found; R1/R3/R4/R5 confirmation is still required. No default is supplied.** |
| `cafile` | Trusted CA PEM file; `None` means the system trust store, never certificate-verification bypass. Private study CAs need an explicit installed bundle. |

The credential JSON has exactly these fields:

| Field | Value source |
| --- | --- |
| `auth_type` | Literal `v3applicationcredential` |
| `auth_url` | Approved HTTPS Keystone v3 URL, ending `/v3` |
| `application_credential_id` | ID provided through the protected owner handoff |
| `application_credential_secret` | One-time secret provided through the protected owner handoff; never log it |

The issued token must use the application-credential method, match `project_id`,
have only `cirrus-swift-reader` as its role, and be unexpired. Token expiry fails
closed; automatic renewal and password/anonymous fallback are not implemented.

## Object interface and policy

`worker.storage.resolve(ref)` accepts exactly `container`, `object_id`, `etag`.
The photo container is `cirrus-photos`; reference reads may also use
`cirrus-references`. Object names match `[A-Za-z0-9][A-Za-z0-9._-]{0,127}`:
1–128 ASCII characters, starting alphanumeric, no slash or traversal components.
The ETag is 32 lowercase hexadecimal characters. The worker verifies the fetched
bytes against that ETag before recognition.

`worker.storage.fetch(resolved_ref, actor="recognition-worker")` performs a
bounded authenticated GET. The reader has no upload/delete method. Container
read ACLs, application-credential access rules and deny cases must additionally
be deployed and verified server-side; role naming alone grants nothing.

For Sprint 2, propose a small shared adapter under the [S02-08/#26 follow-up #148](https://github.com/nine11-tech/CIRRUS/issues/148):
explicit upload, read, and narrowly scoped cleanup operations with separate
writer/reader/cleanup identities and recorded-response tests. R3 alone persists
the reference and outbox event after confirmed storage. Format/size policy,
idempotency and compensation after a DB/outbox failure must be agreed with R3.
Do not copy the whole Sprint 3 PR into the checkpoint or bypass peer review.

## Observed environment and remaining approvals — 8 December 2026

- The existing SSH connection to the Ubuntu VM works. It reports 12 vCPUs,
  34,013 MiB visible RAM and 25,134 MiB available at this observation.
- Kali-to-DevStack Swift at `192.168.204.140:8080` is reachable; anonymous GET
  of the photo container returns 401. This is not an authenticated object-read
  test or a Windows/Docker-network connectivity test.
- The current service catalog advertises **HTTP** for Keystone and Swift.
  That does **not** satisfy this reader's HTTPS requirement. A reviewed HTTPS
  termination/CA plan is needed before live use; do not weaken the reader or
  relabel the HTTP endpoint as HTTPS.
- The local Docker daemon is on Kali, not evidence of Docker on Windows. Its
  filesystem had approximately 9.1 GiB free. Windows physical backing capacity
  needs a fresh reading before deployment or snapshot changes.
- Reader credential availability, its role/access rules and host delivery are
  not yet verified. The credential owner must provision it; transfer through
  authenticated SSH/SFTP into a protected directory outside the checkout, then
  verify owner/mode before startup. Do not use chat, issue bodies, command-line
  secret arguments or a copied administrator profile. Do not move an existing
  credential until its identity, scope and intended destination are confirmed.
- #35 still requires the pinned clean-host rebuild/timing evidence. A read-only
  #36 plan using the post-#134 module and a private state copy returned exactly
  one in-place update: the image's `image_cache_path` changes from the old
  HOME-derived path to `./.terraform/image_cache`. Source file hashes match the
  reviewed module; the original state remained unchanged. No create/delete was
  planned, and no apply was performed. Applying the verified change and recording
  a subsequent no-change plan still require approval and execution. No
  rebuild, apply or cloud resource mutation is authorized by these observations.

R5's #146 Swift rehearsal uses tempauth, not Keystone application credentials.
Its identity file is not interchangeable with this credential JSON. R2/R4/R5
must agree the adapter/configuration boundary for the separate rehearsal and
DevStack modes. A stand-in or container rehearsal is not #37 acceptance evidence.

See [least-privilege operations](least-privilege-swift.md) for the detailed
reader policy and captured-response validation. Keep #37's acceptance boxes open
until the real endpoint, PostgreSQL, Kafka and worker pass one correlated run.
