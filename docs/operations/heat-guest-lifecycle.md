# Heat guest topology and lifecycle

`cirrus-cluster.yaml` is a JSON-form Heat template so the offline validator needs
no YAML dependency. It creates only three Nova servers and consumes the image,
network and bootstrap security-group identifiers owned by Terraform.

Every server sets `image_update_policy: REBUILD` and
`flavor_update_policy: RESIZE` explicitly. On an image change, Heat asks Nova to
rebuild the guest from the new image. The image-backed root filesystem is rebuilt:
PostgreSQL or Kafka data stored there is lost. This is the supported rebuild path
for the target libvirt driver; `REBUILD_PRESERVE_EPHEMERAL` is not supported by
that driver. This issue defines no Cinder/data-volume, backup or restore path, so
an image update must not be treated as data-safe.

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
and `update_allowed` flags captured from Heat's pinned Nova server schema in
`tests/fixtures/heat/nova-server-property-schema.json`. It is not live Heat verification. S03-20 must exercise
the real stack before any lifecycle claim is treated as observed behavior.

| Property change | Classification | Effect and documented assumption |
| --- | --- | --- |
| `image` | `rebuild` | The explicit policy rebuilds the guest from the new image; all data on its image-backed root disk is lost. |
| `image_update_policy` | `in_place` | Heat's schema permits updating the policy without replacing the server; the policy controls a later image change. |
| `key_name` | `replace` | Heat's schema marks keypair changes as replacement updates; the old server and its root disk are deleted. |
| `flavor` | `resize` | The explicit `RESIZE` policy requests Nova resize instead of replacing the server. Live success remains an S03-20 check. |
| `flavor_update_policy` | `in_place` | Heat's schema permits updating the policy without replacing the server; the policy controls a later flavor change. |
| `networks` | `in_place` | Heat's schema permits updates without server replacement; the exact interface attach/detach result needs live verification. |
| `security_groups` | `replace` | Heat's pinned schema does not allow in-place changes. Replacing the server deletes its image-backed root disk and any PostgreSQL/Kafka data stored there. |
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
