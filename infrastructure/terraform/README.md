# Terraform infrastructure

`network-image/` contains the S02-16 private Neutron network, restricted bootstrap
SSH group and checksum-gated Glance image module. It uses `filesha256` (lowercase
hexadecimal) and enforces canonical RFC1918 `/24` subnets plus `/24` through `/32`
admin CIDRs. It is schema-validated but has not been applied. The
`swift-containers/` module provisions the two default private object containers
and permits only scoped Keystone UUID or role ACLs. Both modules use the pinned
Terraform/OpenStack provider versions and independent lock files.

`make swift-container-plan` runs the offline S02-02 contract fixtures; it makes no
OpenStack requests and does not read or create Terraform state. The module's
`mock_plan.tftest.hcl` also uses Terraform's mock OpenStack provider for a real
Terraform plan-mode test without cloud credentials. Live apply is tracked
separately and must not be inferred from either test.
