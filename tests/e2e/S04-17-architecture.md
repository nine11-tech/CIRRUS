# S04-17 preliminary architecture

The [synthetic deployment inventory](../../apps/web/architecture/S04-17-inventory.synthetic.json)
describes the CIRRUS target at baseline
`b3c202e125b819fda54dd64d75277d93ec3c0f09`. The diagrams show repository
configuration, planned placement, synthetic examples and limitations. An
inventory entry records its own scope and sources. Runtime observations come
from S04-18. R1 owns S04-17, with dependencies S01-17 and S04-18 (#79).
[Canonical roadmap](../../roadmap.html#s04-17) ·
[Official brief text](../../docs/source/requirements.txt) ·
[Merged S01-17 evidence](S01-17-architecture.md)

## Reading the diagrams

| Status | Meaning in this sample |
| --- | --- |
| Configured | A checked-in definition, contract, executable local component or configuration supports the specific item. For example, configured Nova guest boxes describe Heat server definitions. Their k3s roles and sizes are placement targets. |
| Planned | The target design defines the item, or the repository covers only part of the target path. |
| Synthetic | The item represents a sample actor or adapter-backed workflow. |
| Unavailable | The capability, approval or final integration proof is unavailable in this sample. |

`deployment.svg` uses nested boxes for placement and trust boundaries.
`connections.svg` shows directed requests, data movement, provisioning,
operational dependencies and Kafka delivery. A row represents the named
operation, so a read request points toward the serving component while CSV
return and model transfer point toward the recipient. Every inventory component
and flow has one or more repository-relative source files in its `sources`
array. The SVG groups retain the record identifier, status and a source tooltip.
Connection groups also carry source and target component IDs. Kafka routes read
producer, topic, consumer group and DLQ from the checked-in catalogue and
retain the envelope schema references.

Before rendering, the generator checks each required connection's directed
endpoints against the S01-17 views, REST contracts and infrastructure
definitions. It also checks parent boundaries against the single-host plan
and placement decision. The displayed gateway boundary represents its
logical trust boundary. The Kafka v1 contract supplies producer assignments,
and the DLQ schema defines the required business topics and consumer groups.
Any missing route or incorrect producer, consumer group or DLQ fails validation.

## Traceability

| Inventory or diagram area | Component and connection coverage | Sources |
| --- | --- | --- |
| External, tenant and application boundaries | Teacher browser and administration, teacher web UI, planned gateway, Keystone-backed auth and action/module scoping. Five SaaS service boundaries for auth, students, recognition, attendance and notifications. | [Functional design](../../apps/web/architecture/functional.drawio), [REST and event contracts](../../contracts/README.md), [threat model](../../docs/security/threat-model.md) |
| Application connections | Official roster import and lookup, session snapshot binding, photo upload, job/result reads, reconciliation, current human review, audited finalization, P/A CSV and scoped notification status. | [OpenAPI contracts](../../contracts/README.md), [attendance rules](../../docs/domain/attendance-rules.md), [web fixture](../../apps/web/README.md) |
| Storage and platform connections | Private Swift session photos, references and planned immutable model artifacts. Scoped writes/reads, verified ephemeral model cache, service-owned PostgreSQL schemas/roles and planned same-guest PostgreSQL/Kafka PVs. | [Swift object contract](../../docs/operations/swift-object-contract.md), [reference enrollment](../../docs/operations/reference-enrollment.md), [model pins](../../services/recognition/experiments/models.lock.json), [PostgreSQL schema](../../docs/architecture/postgresql-schema.md), [volume design](../../docs/operations/single-host-architecture.md) |
| Kafka routes | `photo.stored`, `recognition.completed`, `attendance.generated` and `notification.requested` from producer through topic to consumer group and consumer-specific DLQ. Both notification groups belong to the notifications service. The `delivery.failed` envelope carries minimized failure metadata. | [Topic catalogue](../../infrastructure/kafka/topics.json), [Kafka v1 rules](../../contracts/README.md#kafka-producers-consumers-and-dlq), [DLQ schema](../../contracts/kafka/v1/delivery.failed.schema.json) |
| Cloud and provisioning | One physical PC and DevStack VM, six OpenStack IaaS services outside k3s, scoped Terraform network/image/container definitions, planned Heat invocation, three Heat-defined Nova guests and their k3s roles. Operator-side Docker builds supply images for workloads on the PaaS-like k3s platform. | [Deployment design](../../apps/web/architecture/deployment.drawio), [placement and service models](../../docs/decisions/0005-single-host-service-model.md), [DevStack example](../../infrastructure/devstack/local.conf.example), [Heat topology](../../infrastructure/heat/cirrus-cluster.yaml), [Terraform modules](../../infrastructure/terraform/README.md) |
| Operations and security | Pinned CI checks, planned sanitized telemetry and lag-driven scaling, single-host capacity and failure limits, private ACLs, object expiry, target TLS/encryption and scoped secrets. Real biometric ingestion and full automated target release lack final approval or proof in this sample. | [Foundation CI](../../.github/workflows/foundation.yml), [resource budget](../../docs/operations/single-host-architecture.md), [Swift security](../../docs/operations/swift-security-verification.md), [TLS probes](../../scripts/tls/README.md), [privacy requirements](../../docs/security/privacy.md), [release rehearsal](../../docs/evidence/sprint-4/S04-15.md) |

## Regenerate locally

From the repository root, use the repository's Python 3.12+ baseline to
generate the vector diagrams. The generator uses the standard library. The
optional raster export below uses the existing local ImageMagick command and
DejaVu Sans. Keep the default output under the existing ignored `.local/`
directory, especially the PNG files covered by #154.

```sh
python3 scripts/architecture/deployment_diagram.py
for view in deployment connections; do
    magick -density 192 -background white ".local/S04-17/${view}.svg" \
        -strip "PNG24:.local/S04-17/${view}.png"
done
magick identify .local/S04-17/deployment.png .local/S04-17/connections.png
```

The PNGs render at 2× the SVG canvas. The same inventory and catalogue yield
byte-identical SVGs even if inventory records or their source lists are
reordered. Raster bytes can vary with the installed renderer and font versions.
Use `--inventory` to validate and render another version 1 synthetic sample
and `--output-dir` to choose a separate local destination.

```sh
python3 -m unittest discover -s tests -p 'test_deployment_diagram.py' -v
python3 -m unittest discover -s tests -p 'test_architecture*.py' -v
make validate
make ci
```

This is preliminary work for #78. #79 provides the real deployment inventories,
verification of live components and limitations, and the basis for regenerating
the final diagrams and integrating them into the report and slides.
