# Swift object contract (offline)

S03-07 supplements this preserved offline experiment with the
[synthetic retention workflow](privacy-retention.md). The new SwiftExpiry boundary
uses HEAD/POST via an injected transport, supports both Swift expiry headers and
verifies the stored absolute deadline. Owner-local PostgreSQL reconciliation and
audit distinguish scheduling from API absence and metadata deletion. It does not
establish live Swift, physical deletion or backup erasure evidence.

## Scope

S01-10 defines a replaceable object-storage boundary and checks it without a live
Swift service. The local adapter stores only synthetic bytes in memory. It performs
no network, Keystone, encryption or durable deletion operation.

The interface returns `container`, `object_id`, `etag` and `delete_at`. Reads and
deletes require an explicitly scoped actor. Objects are private by default, expire
at the exact retention boundary, and expose distinct denied, missing, expired,
conflict and invalid-input failures. Object content is never logged.

## Run

```sh
make swift-contract
python3 -m unittest tests.test_swift_adapter -v
```

The Terraform contract accepts only a protected `cloud_name`, container names and
a positive retention value. It contains no endpoint or credential and creates no
resources yet. The 86400-second default is synthetic test data, not an approved
production retention policy.

## Integration boundary

Swift object metadata POST replaces user metadata (`X-Object-Meta-*`) with the
metadata included in that request; expiry scheduling sends no user metadata and
therefore must not be used where those metadata must be retained without first
designing a safe preservation strategy. The expiry POST has no request body or
Content-Type header, so it does not replace the object's stored content type.

- S02-02 will add provider-backed private Swift containers and mock-plan ACL proof.
- S02-17/S02-18 will provide live DevStack/Terraform evidence on the designated host.
- S02-07 will replace the local adapter with recorded real-client behavior.
- Production retention, encryption and erasure require the later privacy/security
  work and institutional approval.
