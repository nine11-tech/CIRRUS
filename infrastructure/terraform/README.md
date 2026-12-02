# Terraform infrastructure

`swift-contract/` defines the secret-free input/output boundary for private Swift
containers. It is intentionally not a provider or resource implementation: real
container creation, ACL planning and apply evidence belong to S02-02 and later
integration checkpoints.

Authentication is selected by `cloud_name` and supplied externally through a
protected `clouds.yaml` or environment. URLs, passwords, tokens and application
credentials must never be committed. Run `make swift-contract` with Terraform
1.17.1. The gate uses Terraform's parser and plan JSON with backend access,
module downloads and provider installation disabled; it checks the evaluated
private output and rejects configured resources, data sources, modules,
ephemeral resources and provider configuration. It also runs negative plans for
the adapter's invalid-input boundaries. No OpenStack credentials, provider or
API are used. CI downloads Terraform from HashiCorp's official release site and
verifies the pinned SHA-256 before running the same check. Passing this contract
check does not claim that containers were provisioned or deployed.

`network-image/` contains the S02-16 private Neutron network, restricted bootstrap
SSH group and checksum-gated Glance image module. It uses `filesha256` (lowercase
hexadecimal) and enforces canonical RFC1918 `/24` subnets plus `/24` through `/32`
admin CIDRs. It is schema-validated but has not been applied. The
`swift-containers/` module provisions the two default private object containers
and permits only compact 32-hex Keystone IDs or role ACLs. Its default photo and
reference names match S01-10 (`cirrus-photos` and `cirrus-references`); the module
returns those names and `default_retention_seconds` through the shared storage
contract output. Retention is an object-level policy consumed by the adapter,
not a container expiry setting configured by Terraform. Both modules use the pinned
Terraform/OpenStack provider versions and independent lock files.

`make swift-container-plan` runs the offline S02-02 contract fixtures; it makes no
OpenStack requests and does not read or create Terraform state. The module's
`mock_plan.tftest.hcl` also uses Terraform's mock OpenStack provider for a real
Terraform plan-mode test without cloud credentials. Live apply is tracked
separately and must not be inferred from either test.
