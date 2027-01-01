# S02-18 — live Terraform evidence

Observed 6 December 2026 on the designated Ubuntu DevStack VM. This records
project-scoped Terraform execution for the merged S02-02 and S02-16 modules. It
does not claim the candidate Ubuntu image is a final team-approved pin, nor does
it claim the S02-19 application workflow or three-guest topology was tested.

## Source and execution boundary

| Item | Observed |
| --- | --- |
| Source revision | `dev` at `2859ff8519893f15f4bae4ded6be7035cb1bdad2` |
| Swift module | Merged S02-02 module; its tracked files and lockfile were staged to a separate private VM directory |
| Network/image module | S02-16 module; SHA-256 comparisons of the applied `.tf` and lock files matched the `dev` tree |
| Terraform | `1.17.1` |
| OpenStack provider | `terraform-provider-openstack/openstack` `3.4.0`, locked by `.terraform.lock.hcl` |
| Cloud auth | `devstack-alt-member` selected from the protected `clouds.yaml`; no password, token, or endpoint credential is published |

The scoped profile authenticated and performed the project-level operations.
Terraform state remained on the VM, outside Git. The state files are mode `0600`
and owned by the VM service account; the parent directory for the staged Swift
module is mode `0700`. The protected cloud configuration is also mode `0600`.

After review, the staged Swift module and lock file were compared byte-for-byte
by SHA-256 with `dev` at the source revision above. All tracked execution inputs
matched:

| File | SHA-256 |
| --- | --- |
| `main.tf` | `2f1a91ccf9e3855c9e7492b15126d7dbdd42d4f8d90723cbe1fa48ba55815da4` |
| `variables.tf` | `243af4e428ff2b9e2234c16bcb78e2815bde0bb4fb53337f52e45f5867bddc7f` |
| `outputs.tf` | `9dc32c0d9aa64c281368c8d94e42fb9c25b7882128121f34736755d7d2ace1d7` |
| `versions.tf` | `c4174309e6bbd193886693c9f0f382353d5c97d4196c97dd21a4842d7ff40717` |
| `mock_plan.tftest.hcl` | `8de5a62225a55e5421ed955191aa2d772c11874625b1a60d8d83b44e830ec54e` |
| `.terraform.lock.hcl` | `a40cc940c40d78ad3a1f17f2fdae26fb1f1255fc26b17e3dc5a915545c6ea861` |

## Validation and apply results

| Module | Plan | Apply | Idempotency check |
| --- | --- | --- | --- |
| S02-02 private Swift | 2 add, 0 change, 0 destroy | 2 created | Second `terraform apply`: 0 add, 0 change, 0 destroy |
| S02-16 network/image | 6 add, 0 change, 0 destroy | Six resources are present in state and active in OpenStack | Subsequent plan and apply: no changes |

The Swift module passed `terraform fmt -check`, `terraform init -backend=false
-lockfile=readonly`, `terraform validate`, and all 10 mock-provider Terraform
tests on Terraform 1.17.1. The offline Swift fixture planner and its 9 Python unit
tests also passed. They are contract checks, not substitutes for the live results
above.

The S02-16 network/image module also passed `terraform fmt -check` and
`terraform validate` on the VM during the 6 December recheck. The original
pre-apply plan recorded six additions and no changes or destroys. The apply
output itself was not retained; a read-only state inspection found six resource
instances, all resources were previously observed active, and the fresh plan
reported no changes. This distinguishes the saved plan and current state from an
unavailable historical CLI summary.

A later read-only recheck on 2026-12-06 found one environment-only difference
when the network/image plan ran under the VM account's configured `$HOME`: the
provider's default `image_cache_path` differed from the value recorded by the
earlier apply. The plan contained zero creates and zero destroys; no plan was
applied. Re-running with the same `$HOME` context as the earlier apply returned
`No changes` (detailed exit code 0). This cache path is local provider metadata;
the code uses `local_file_path` for the image upload. For a future repeatable
run, the team should decide whether to pin `image_cache_path` explicitly rather
than rely on the shell's `$HOME`.

The live Terraform state and the network/image state backup were also checked on
the VM; both are mode `0600`, with their working directories mode `0700`.

## Current read-only recheck

At `2026-12-06T02:39:50Z`, both approved Terraform working directories were
planned again without applying changes. The Swift plan reported `No changes`.
The network/image plan also reported `No changes` when run with its previously
saved input values; those values were read from the protected plan file in
memory and were not printed or published. The current state and saved plan files
in both approved directories are mode `0600`.

The same read-only VM check found Keystone, Nova API/compute, Placement, Glance,
Neutron, Cinder API/volume, Swift and Heat service units active, with zero failed
systemd units. Nova compute is active with zero restarts and retains its
Keystone-after dependency. A global OpenStack service-catalog query using the
limited project profile returned HTTP 403; this is recorded as a permission
boundary, not as evidence that services are unhealthy. Horizon's Agent AI panel
showed two Codex-tagged lab guests as shut off; neither was changed. The S02-17
report separately says three pre-existing lab VMs were left untouched during the
5 December tenant test. These observations have different dates and scopes; the
filtered Agent AI panel does not enumerate all project VMs, and this report does
not infer that another VM was deleted or changed.

The latest Windows physical-drive reading supplied for this recheck was
110,555,688,960 bytes free (about 102.96 GiB), about 2.96 GiB above the 100 GiB
readiness floor. This is a user-reported host measurement, not a new execution
of the readiness probe. Recheck before any image, snapshot or larger guest
deployment because the remaining margin is small.

### Follow-up verification, 6 December

The readiness probe was subsequently rerun against the proposed budget. It
returned `READY` with 102.96 GiB effective physical-backed capacity, 435.63 GiB
free at `/opt/stack/data`, 34,013.42 MiB Linux-visible RAM, 12 vCPUs and a
successful KVM API/create-VM probe. The sanitized result is included in the
[S02-17 evidence PR](https://github.com/nine11-tech/CIRRUS/pull/127). The
physical Windows value remains owner-supplied, not measured from Linux.

Both approved Terraform working directories were then planned again against the
current live state using the exact variable values recovered in memory from
their protected saved plans. Both returned Terraform's detailed exit code `0`
(`No changes`); no apply was run. This is a fresh idempotency check, separate
from the earlier 02:39 UTC recheck.

## Live resources

| Resource | Observed configuration and result |
| --- | --- |
| Swift photo container | `cirrus-photos`; default empty ACLs; `force_destroy=false`; anonymous GET returned HTTP 401 |
| Swift reference container | `cirrus-references`; default empty ACLs; `force_destroy=false`; anonymous GET returned HTTP 401 |
| Neutron network | `cirrus-private`, active, tenant-private and non-external |
| Subnet | `cirrus-private-subnet`, `10.20.0.0/24`, DHCP enabled |
| Security group | `cirrus-ssh`; default rules deleted; only observed ingress is TCP/22 from the designated `/32`; no router or egress was created |
| Glance image | `cirrus-ubuntu-minimal-24.04-20261203`, active, private and protected; 244,645,888 bytes |

Because `delete_default_rules = true` removes default ingress **and egress**,
the security group currently permits no guest egress. Adding a router later will
not by itself enable outbound traffic; an explicit, reviewed egress rule is also
required. No such rule is part of this S02-16 module.

The local Ubuntu 24.04 minimal amd64 qcow2 was checked against the signed dated
Canonical [`SHA256SUMS` release](https://cloud-images.ubuntu.com/minimal/releases/noble/release-20261203/)
before upload. SHA-256:
`104057a8e744fa36b713544e6b8e73dc7af2ecbfd4fc24914b518b708906041d`. The image
remains a candidate pending S01-13 boot/cloud-init/kernel-module validation.

No guest was created by S02-18. Existing lab guests were left powered off. The
network has no router or external gateway, so this result does not demonstrate
guest egress, SSH access, or a Kubernetes-ready network.

## Correction and cleanup record

An initial staged copy did not match the merged S02-02 module: it defined
`cirrus-attendance-photos` and `cirrus-student-photos`, whereas the merged module
defines `cirrus-photos` and `cirrus-references`. Before cleanup, OpenStack showed
zero objects and zero bytes in each of the two initial containers. A saved
Terraform destroy plan contained exactly those two containers and no other
resources; that plan was applied, and both containers disappeared. No object data
was removed. The merged module was then staged separately, validated, planned,
and applied as recorded above. Its state is separate and protected.

This correction is recorded to distinguish the final approved-module result from
the initial staging mistake. The four container names should not be interpreted
as four intended application stores: only `cirrus-photos` and
`cirrus-references` remain.

## Sanitized operator-input archive

The recoverable 5 December S02-17 user-request excerpts are preserved in
[S02-18-prompt-log-2026-12-06.md](S02-18-prompt-log-2026-12-06.md).
They are not the original prompts for this 6 December Terraform run, which
were not recovered. That archive is distinct from the shell commands below; it does
not include system/developer instructions, model reasoning, or credentials.

**Later note (1 January 2027):** the operator reported the inputs of the 6 December
runs from private local session records. They are a goal and short answers, not a
separate Terraform prompt. The appendix quotes them and says which items the committed
evidence confirms: [Inputs of the 6 December Terraform runs](../../report/ai-prompts-appendix.md#inputs-of-the-6-december-terraform-runs-operator-reported-1-january-2027).
They are not in this committed archive. The statements above are kept as the record of
what was known before.

The following command sequence records the actual reproducible Terraform inputs
and gates used. The cloud profile name is safe to identify; its credential values
and the `clouds.yaml` contents are intentionally excluded.

```sh
terraform version
terraform fmt -check
terraform init -backend=false -lockfile=readonly
terraform validate
terraform test
terraform plan -out=live.tfplan
terraform apply live.tfplan
terraform apply -auto-approve
```

The Swift execution selected `TF_VAR_cloud_name=devstack-alt-member` and
`OS_CLIENT_CONFIG_FILE=/etc/openstack/clouds.yaml`. The network/image execution
used module defaults for the network name and subnet and supplied the restricted
SSH CIDR, dated image path/name, and the SHA-256 above through Terraform
variables. No
password, token, Terraform state, private key, or raw service log is included.

The temporary-container cleanup used a saved `terraform plan -destroy` followed
by `terraform apply cleanup.tfplan`, after verifying the exact two target
containers were empty. No broader destroy operation was run.

## Acceptance boundary and next work

The live resources, private Swift access, checksum-gated image upload, and
no-change re-apply are demonstrated. S02-18 still needs reviewer acceptance of
this evidence. S02-17 issue #35 remains open for the DevStack pin difference and
timed clean-host rebuild. S02-19 remains untested: no synthetic upload-to-Swift,
Kafka dispatch, recognition-worker consumption, completion event, or PostgreSQL
object-reference verification was performed here.

The prompt log contains exact 5 December S02-17 excerpts and separately labelled
reconstructed context, neither of which recovers the 6 December Terraform
prompts. The command sequence above remains the reproducible technical operator
record, not conversational provenance. The later
[accepted #36 deviation](https://github.com/nine11-tech/CIRRUS/issues/36#issuecomment-7853784396)
records technical acceptance without claiming those original prompts were found.
The earlier acceptance-state statements above describe this report's original
boundary, not the current GitHub issue status. No credentials, private keys,
Terraform state, or raw service logs are included.
