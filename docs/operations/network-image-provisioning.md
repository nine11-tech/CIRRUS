# Neutron and Glance provisioning

## Offline verification

```sh
make network-image-plan
python3 -m unittest tests.test_network_image_plan -v
terraform -chdir=infrastructure/terraform/network-image init -backend=false -lockfile=readonly
terraform -chdir=infrastructure/terraform/network-image validate
```

The fixture planner never contacts OpenStack. It enforces the same contract as the
module:

- `subnet_cidr` is a valid, canonical RFC1918 IPv4 `/24` network address with no
  host bits.
- `admin_cidr` is a valid IPv4 CIDR with a prefix length from `/24` through `/32`;
  `0.0.0.0/0` is rejected.
- Default security-group rules are deleted and exactly one restricted TCP/22
  ingress rule remains.
- `image_sha256` is 64 lowercase hexadecimal characters and matches the simulated
  bytes; Terraform base64 SHA-256 output is rejected.

Invalid range, host-bit, public `/1` admin, malformed CIDR, base64 digest,
world-open SSH and checksum mismatch fixtures fail closed.

## Planning and checksum behavior

`filesha256(var.image_path)` is evaluated during planning and returns lowercase
hexadecimal, not base64. The local image must exist and be readable before
`terraform plan`; Terraform does not download it. Verify the signed upstream
checksum outside Terraform and supply the same SHA-256 plus the local file path
through an ignored variable file.

## Security group, egress and routing

`delete_default_rules = true` removes OpenStack's default security-group rules,
including egress. This module adds only one TCP/22 ingress rule. It creates no
router, gateway or external network attachment, so guests have no egress path.
k3s installation and container image pulls require later egress and routing work;
add and review that separately rather than opening egress here.

## Later live use

1. Download the dated Ubuntu 24.04 minimal amd64 qcow2 and its signed checksum file.
2. Verify the signed checksum outside Terraform and supply the same SHA-256 plus the
   local file path through an ignored variable file.
3. Select a protected `clouds.yaml` entry with `cloud_name`; do not pass credentials
   or endpoints in source or command history.
4. Run plan and apply only after S02-17 proves Neutron and Glance healthy.
5. Confirm the second apply has no changes under S02-18.
6. Before `terraform destroy`, unprotect the Glance image (for example
   `openstack image set --unprotected <image-id>`); OpenStack refuses to delete a
   protected image.

The SSH-only group is for bootstrap. Kubernetes workload/API/overlay rules belong
to their later owned task and must be separately reviewed; this module does not open
them preemptively.
