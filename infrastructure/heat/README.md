# Heat guest topology

`cirrus-cluster.yaml` owns exactly three Nova servers: the k3s control node,
general worker and recognition worker. Terraform owns the supplied network,
security group and image; Kubernetes later owns workloads. The Heat template does
not duplicate those resources.

Every host-specific value is a parameter. Image, network, keypair and each flavor
also declare Heat custom constraints (`glance.image`, `neutron.network`,
`nova.keypair`, `nova.flavor`). Every server explicitly uses
`image_update_policy: REBUILD` and
`flavor_update_policy: RESIZE`. An image change rebuilds the image-backed root
filesystem and loses PostgreSQL/Kafka data stored there. Security-group and
keypair changes replace each guest and likewise delete root-disk data. The target
libvirt driver does not support `REBUILD_PRESERVE_EPHEMERAL`. This issue has no
Cinder/data-volume, backup or restore path.

Address outputs use `get_attr` with `networks/<network_id>/0`; no address is
hard-coded. `make heat-template` validates the template, fixture outputs,
the matching resource behind each server ID, the parameter behind the network
ID, names derived from `name_prefix`, and rejection of IPv4/IPv6 literals,
constraints, explicit image policy, static lifecycle classification and the
deterministic create/update/no-op/delete revision comparison without needing a
Heat endpoint. See
[the lifecycle runbook](../../docs/operations/heat-guest-lifecycle.md) for the
property-by-property assumptions. Real stack creation, `user_data`/config-drive
injection and egress remain S03-20 prerequisites after the cloud and network
integration checkpoints.
