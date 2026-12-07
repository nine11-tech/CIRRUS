# Neutron network and Glance image module

This S02-16 module creates a private tenant network, one canonical RFC1918 `/24`
subnet, a security group with default rules removed and only restricted TCP/22
ingress, and a private, protected Glance image. Authentication comes from a named
`clouds.yaml` entry; Terraform source and variables contain no endpoint or credential.

## Input contracts

- `subnet_cidr` must be a valid, canonical RFC1918 IPv4 `/24` network address with no
  host bits, for example `10.20.0.0/24`.
- `admin_cidr` must be a valid IPv4 CIDR with a prefix length from `/24` through
  `/32`. `0.0.0.0/0` is always rejected.
- `image_sha256` must be exactly 64 lowercase hexadecimal characters.

Validation uses only guarded Terraform functions, so malformed input fails the
validation instead of throwing an evaluation error.

## Image verification

The operator downloads the dated Ubuntu 24.04 minimal amd64 qcow2 separately and
verifies its signed upstream checksum. Terraform compares the local bytes with
`filesha256(var.image_path)` before upload. `filesha256` returns lowercase
hexadecimal, not base64, and reads the image during planning, so the file must be
present and readable before `terraform plan`. Never commit the image, `clouds.yaml`,
state or plan files.

The provider cache path is explicitly `${path.module}/.terraform/image_cache`,
inside the ignored Terraform directory. Provider 3.4.0 otherwise derives this
attribute from the operator's `HOME`, which produced an unnecessary image update
when the S02-18 plan was repeated from another shell. The module uploads the
verified local file; it does not download an image into this cache.

An existing state created with the provider default will show one in-place
`image_cache_path` update on its next plan. Review that migration before applying;
this configuration change alone does not migrate live state or demonstrate a
no-change plan against the old state.

## Network and destroy notes

`delete_default_rules = true` removes OpenStack's default security-group rules,
including egress. This module adds only one TCP/22 ingress rule. It creates no
router, gateway or external network attachment, so guests have no egress path.
k3s installation and container image pulls require later egress and routing work
owned by a separate task; do not add those rules here.

The Glance image is protected. Unprotect it before `terraform destroy`; OpenStack
refuses to delete a protected image.

`make network-image-plan` runs the deterministic fixture plan, including invalid
network, host-bit, public `/1` admin, base64 digest and checksum failures. Terraform
1.17.1 generated the committed multi-platform OpenStack provider 3.4.0 lock and
successfully ran `terraform validate` on the Ubuntu VM. No live plan or apply is
claimed here; S02-18 performs those operations after the real six-service DevStack
bootstrap.
