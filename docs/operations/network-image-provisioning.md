# Neutron and Glance provisioning

## Offline verification

```sh
make network-image-plan
python3 -m unittest tests.test_network_image_plan -v
terraform -chdir=infrastructure/terraform/network-image init -backend=false -lockfile=readonly
terraform -chdir=infrastructure/terraform/network-image validate
```

The fixture planner never contacts OpenStack. It proves that the network is private,
the subnet is a valid private `/24`, SSH is limited to a supplied administrator CIDR,
default security-group rules are deleted, and the image digest is well formed and
matches the simulated bytes. Invalid range, world-open SSH and checksum mismatch
fixtures fail closed.

## Later live use

1. Download the dated Ubuntu 24.04 minimal amd64 qcow2 and its signed checksum file.
2. Verify the signed checksum outside Terraform and supply the same SHA-256 plus the
   local file path through an ignored variable file.
3. Select a protected `clouds.yaml` entry with `cloud_name`; do not pass credentials
   or endpoints in source or command history.
4. Run plan and apply only after S02-17 proves Neutron and Glance healthy.
5. Confirm the second apply has no changes under S02-18.

The SSH-only group is for bootstrap. Kubernetes workload/API/overlay rules belong
to their later owned task and must be separately reviewed; this module does not open
them preemptively.
