# S04-04: Swift access, retention and encryption response probes

Run from the repository root:

```sh
python3 -m unittest tests.test_swift_security_probe -v
python3 -m scripts.checks.swift_security_probe /protected/path/sanitized-transcript.json
```

The command evaluates recorded observations. It performs no network requests,
uploads, deletes, credential handling or configuration changes. A passing
transcript is not independently authenticated live deployment evidence.

## Required observations

Schema version 1 requires an explicit unique `expected_containers` inventory,
integer epoch `observed_at`, approved positive `max_retention_seconds`, and one
entry per container under `containers`. Inventory must include at least
`cirrus-photos` and `cirrus-references`, the S02-02 default stores; extra stores
must also have observations. A one-container or fabricated substitute inventory
cannot pass. The unit-test `valid_transcript()` is a
synthetic schema example, not a live report.

For every container record:

- `name` must match the inventory exactly, with no duplicates or omissions.
- `head` records status 204, collected with Swift-owner privileges, and
  `head_as_owner` must be the boolean `true`. Swift omits empty ACL headers and
  strips ACL headers for non-owners. Therefore an absent `X-Container-Read` or
  `X-Container-Write` is treated as empty only with this owner provenance; do not
  manufacture empty headers in the recorded response. Present scoped ACLs follow
  the S02-02 contract; public/referrer and unsupported wildcard ACLs still fail.
  A false, missing or non-boolean owner assertion fails. This is an operator
  attestation, not independently verified identity evidence.
- `anonymous_get` records 401 or 403 with a `headers` object. A 404, timeout,
  redirect or server error cannot establish denied access to an existing sample.
- `objects` contains at least one named synthetic object sample. Each records a
  successful status-200 `head`, an explicit `X-Delete-At` epoch strictly after
  observation and no later than the approved retention bound, and a denied
  `anonymous_get`. Expiry is an object attribute, not a container default.
- Every sample has a separate `encryption` record with source
  `operator-backend-roundtrip`: lowercase SHA-256 digests `plaintext_sha256`,
  `backend_sha256` and `roundtrip_sha256`, plus boolean
  `missing_key_rejected`. Backend digest must differ from plaintext; API
  round-trip digest must match it; missing-key failure must be observed.

Header objects are sanitized string-to-string maps. Header names are
case-insensitive and duplicate case variants fail. Status codes must be real
integers, not booleans. Never record authentication tokens or key material.

## Collecting meaningful evidence

An authorized operator must establish the inventory independently, collect
fresh authenticated HEAD and anonymous GET responses against the same actual
objects, and bind backend comparison to those exact objects and deployment.
Use disposable synthetic content; no student data. Capture configuration and
actual ciphertext/decryption observations separately using the S03-16 process.
Hash comparisons alone are not a cryptographic proof: fabricated digests or a
different backend file can fool any transcript evaluator. Preserve provenance
and obtain operator/reviewer verification rather than treating JSON as trusted.

Swift encryption is internal to the cluster. A user-controlled
`X-Object-Meta-Encrypted` label, a successful API GET or container metadata cannot
prove encryption. This probe deliberately rejects labels as the evidence source.
It does not audit every existing object, inspect disks automatically, verify
all proxy replicas or prove that the expirer eventually deletes an object.
Those require separate live deployment checks and expirer observation.

## Test evidence

On 2026-12-07, nine regression methods passed after review corrections, including table-driven failures
for either container's public read/write ACL, anonymous 2xx/404, server errors,
missing samples/owner provenance/encryption, invalid expiry boundaries, mismatched round-trip
digests, plaintext backend comparison and malformed/incomplete inventory.
The passing synthetic example now mirrors a private owner HEAD without ACL
headers. Tests also reject omitted required stores, case-duplicate headers,
CR/LF header values, duplicate objects, malformed digests and unsupported schema
versions. Unexpected fields and credential-bearing headers also fail. These results
satisfy the response-probe test boundary only, not live acceptance.

Sources: [Swift ACLs](https://docs.openstack.org/swift/2026.1/overview_acl.html),
[Object Storage API: expiry and response headers](https://docs.openstack.org/api-ref/object-store/),
[Swift encryption architecture](https://docs.openstack.org/swift/2026.1/overview_encryption.html).
