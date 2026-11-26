# Terraform infrastructure

`swift-contract/` defines the secret-free input/output boundary for private Swift
containers. It is intentionally not a provider or resource implementation: real
container creation, ACL planning and apply evidence belong to S02-02 and later
integration checkpoints.

Authentication is selected by `cloud_name` and supplied externally through a
protected `clouds.yaml` or environment. URLs, passwords, tokens and application
credentials must never be committed. Run `make swift-contract` for the offline
static gate. The module pins Terraform 1.17.1; this check does not claim that the
currently installed local Terraform binary or an OpenStack provider was executed.
