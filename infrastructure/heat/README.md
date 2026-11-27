# Heat guest topology

`cirrus-cluster.yaml` owns exactly three Nova servers: the k3s control node,
general worker and recognition worker. Terraform owns the supplied network,
security group and image; Kubernetes later owns workloads. The Heat template does
not duplicate those resources.

Every host-specific value is a parameter. `make heat-template` validates the
template, fixture outputs and create/update/no-op/delete lifecycle without needing
a Heat endpoint. Real stack creation remains S03-20 after the cloud and network
integration checkpoints.
