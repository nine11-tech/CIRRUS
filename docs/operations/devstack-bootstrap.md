# Single-host DevStack bootstrap specification

S01-13 defines an offline-testable configuration bundle; it does not claim a successful clean
installation. The real designated-host deployment and service evidence belong to S02-17.

The bundle pins DevStack and Heat to full commits from `stable/2026.1` in
`infrastructure/devstack/revisions.env`. The template explicitly enables Keystone, Nova, Neutron,
Glance and Swift. The pinned Heat plugin enables Heat API, CFN API and engine services. Swift uses one
replica because this is a resource-constrained single-host teaching cloud.

Prepare a local configuration without committing credentials:

```sh
cp infrastructure/devstack/local.conf.example local.conf
# Edit only the ignored local.conf and replace both REPLACE_WITH_* values.
python3 scripts/checks/devstack_config.py
```

Clone DevStack, check out the exact `DEVSTACK_REVISION`, and place the populated ignored `local.conf`
in that checkout before running `stack.sh`. Verify the revision with `git rev-parse HEAD`; a branch
name alone is not reproducible. The Heat plugin line already carries its immutable commit.

The validator intentionally works without OpenStack, network access or secrets. Its tests remove one
required service or setting at a time and prove that incomplete configurations fail. A passing offline
validator means the specification is complete, not that DevStack was installed.
