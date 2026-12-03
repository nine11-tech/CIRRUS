# Private Swift containers through Terraform

`infrastructure/terraform/swift-containers/` manages CIRRUS object-storage
containers independently from the network/image module. The defaults create
`cirrus-photos` and `cirrus-references`, matching the S01-10 storage contract;
empty Swift ACLs leave
access restricted to the owning project. The module refuses public/referrer ACLs
and unscoped wildcards. If sharing is later required, only scoped 32-hex Keystone
project/user IDs or role ACL entries are accepted, matching Keystone's actual
unhyphenated IDs. Container names must be unique. `force_destroy = false` avoids
deleting container contents as a side effect of Terraform destroy.

This module intentionally accepts a stricter subset than the S01-10 adapter
contract: names must be 1–63 lowercase letters or digits, with only lowercase
letters, digits, and internal hyphens. A name valid for the adapter contract may
therefore still be refused here.

`default_retention_seconds` is passed through in the Terraform output contract for
the Swift adapter; it is not a container-level expiry configured by this module.
The object adapter applies and verifies the object retention policy.

The OpenStack provider is pinned to 3.4.0 with the repository-reviewed checksums.
Supply only a protected `clouds.yaml` entry name via a local ignored variable file
or the Terraform environment; credentials and state do not belong in Git.

## Offline tests

```sh
make swift-container-plan
python3 -m unittest tests.test_swift_container_plan -v
terraform -chdir=infrastructure/terraform/swift-containers fmt -check
terraform -chdir=infrastructure/terraform/swift-containers init -backend=false -lockfile=readonly
terraform -chdir=infrastructure/terraform/swift-containers validate
terraform -chdir=infrastructure/terraform/swift-containers test
```

The Python fixtures are a small contract-level mock plan; they do not call
OpenStack. The Terraform test uses `mock_provider` and plan mode, so it checks
provider schema and Terraform validation without cloud credentials, network
access, or a real Terraform state. Use the pinned Terraform 1.17.1 runtime. These
tests do not prove DevStack Swift health or a live apply; S02-18 owns those checks.
