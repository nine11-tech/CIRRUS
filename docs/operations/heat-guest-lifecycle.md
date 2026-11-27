# Heat guest topology and lifecycle

`cirrus-cluster.yaml` is a JSON-form Heat template so the offline validator needs
no YAML dependency. It creates only three Nova servers and consumes the image,
network and bootstrap security-group identifiers owned by Terraform.

Every server sets `image_update_policy: REBUILD_PRESERVE_EPHEMERAL` and
`flavor_update_policy: RESIZE` explicitly. On an image change, Heat rebuilds the
server from the new image while asking Nova to preserve ephemeral partitions. The
image-backed root filesystem is still rebuilt: PostgreSQL or Kafka data stored on
that root filesystem is not persistent. This issue defines no Cinder/data-volume,
backup or restore path, so an image update must not be treated as data-safe.

## Inputs, constraints and outputs

Image, network, keypair and each flavor are parameters. The template declares
Heat custom constraints `glance.image`, `neutron.network`, `nova.keypair` and
`nova.flavor` so the target cloud rejects identifiers or names it cannot resolve.
The security group remains a parameter without a custom constraint because this
issue does not require one.

Address outputs use `get_attr: [<server>, networks, <network_id>, 0]`. They do not
use the ambiguous `first_address` attribute and contain no hard-coded address.

## Static property lifecycle classification

This table is a static classification derived from the explicit template policy
and the assumptions below. It is not live Heat verification. S03-20 must exercise
the real stack before any lifecycle claim is treated as observed behavior.

| Property change | Classification | Effect and documented assumption |
| --- | --- | --- |
| `image` | `rebuild_preserve_ephemeral` | The explicit policy rebuilds the image-backed root filesystem while requesting preservation of ephemeral partitions; root-disk application data is lost. |
| `image_update_policy` | `in_place` | Heat's schema permits updating the policy without replacing the server; the policy controls a later image change. |
| `key_name` | `replace` | Heat's schema marks keypair changes as replacement updates; the old server and its root disk are deleted. |
| `flavor` | `resize` | The explicit `RESIZE` policy requests Nova resize instead of replacing the server. Live success remains an S03-20 check. |
| `flavor_update_policy` | `in_place` | Heat's schema permits updating the policy without replacing the server; the policy controls a later flavor change. |
| `networks` | `in_place` | Heat's schema permits updates without server replacement; the exact interface attach/detach result needs live verification. |
| `security_groups` | `in_place` | Heat's schema permits updates without server replacement. |
| `name` | `in_place` | Heat's schema permits updates without server replacement. |

## Offline checks

Run `make heat-template` and `python3 -m unittest tests.test_heat_template -v`.
The fixture supplies every per-host parameter, the expected outputs and the
expected static lifecycle classification.

The digest comparison is only a deterministic desired-revision comparison: it
hashes the template and parameters and maps absent, equal, changed and deleted
states to `CREATE`, `NOOP`, `UPDATE` and `DELETE`. It is not a Heat lifecycle
plan and proves nothing about live Heat idempotence or property behavior.

## Deferred S03-20 prerequisites

- `user_data`/config-drive injection and its update behavior.
- Egress: the template defines no router, floating IP or egress rule; outbound
  connectivity and its security-group policy are prerequisites for S03-20.
- Live verification of the schema-derived lifecycle classification and any durable
  PostgreSQL/Kafka storage or backup design.
