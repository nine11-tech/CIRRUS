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
