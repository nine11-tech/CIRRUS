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

## S02-19 HTTPS adapter

`infrastructure/swift/http_adapter.py` is the separate network adapter for the
integration checkpoint. It accepts only verified HTTPS endpoints, TLS 1.2 or
newer, an explicit CA/system trust store, no redirects and no environment proxy.
Its credential file is a single-link regular file owned by the process and mode
0400 or 0600. `v1tempauth` is limited to the SAIO rehearsal; a
`v3applicationcredential` is scoped to its configured Keystone project and exact
service role. The service adapter exposes separate upload and read capabilities;
the checkpoint runner keeps its independent probe and cleanup client outside it.

The immutable Kafka reference contains exactly `container`, `object_id` and
`etag`; URLs and credentials never enter the event. The uploader reserves an
unpredictable object ID in PostgreSQL, then uses `If-None-Match: *` for a
create-only PUT. It confirms ETag and `X-Delete-At` with metadata-only HEAD.
After a lost PUT response, `inspect(container, object_id)` reconciles the same
reservation without reading photo bytes or overwriting/deleting the object.
Recognition reads use `If-Match`, stop after the configured encoded limit plus
one byte, and verify both the Swift ETag and local MD5. This adapter exposes no
delete operation. Retention has no production default and must be supplied by
protected configuration.

These interfaces have local recorded-response tests. They do not claim a live
DevStack/Swift checkpoint; sanitized real-component evidence belongs on #37.

## Integration boundary

Swift object metadata POST replaces user metadata (`X-Object-Meta-*`) with the
metadata included in that request; expiry scheduling sends no user metadata and
therefore must not be used where those metadata must be retained without first
designing a safe preservation strategy. The expiry POST has no request body or
Content-Type header, so it does not replace the object's stored content type.

- S02-02 will add provider-backed private Swift containers and mock-plan ACL proof.
- S02-17/S02-18 will provide live DevStack/Terraform evidence on the designated host.
- S02-19 adds the recorded-response HTTPS adapter without replacing the offline
  S01-10 fake used by contract tests.
- Production retention, encryption and erasure require the later privacy/security
  work and institutional approval.

Set `CIRRUS_SAIO_REHEARSAL=1` on each service only for the isolated SAIO run.
Without that setting the services reject TempAuth credential files. Keystone
application credentials derive project scope from the credential itself. The
adapter verifies the returned project and role and uses the configured HTTPS
Swift endpoint independently of the catalog.
