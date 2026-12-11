# S02-18: approved post-#134 cache-path reconciliation

Observed 8 December 2026; related to #36 and checkpoint #37. This is a
follow-up to the [6 December live Terraform evidence](S02-18-live-terraform-2026-12-06.md),
not a replacement for the original execution or a clean-host rebuild claim.
The [sanitized structured result](S02-18-cache-reconciliation-2026-12-08.json)
records the source hashes, approvals and outcomes.

## Scope and authorization

PR #134 pins `image_cache_path` to `${path.module}/.terraform/image_cache`.
The existing live execution still held its old HOME-derived cache path. Before
any change, a reviewed-module plan against a private state copy showed exactly
one in-place update and no create/delete actions. The original state SHA-256
remained unchanged during that preliminary check.

The operator was asked for approval to back up the module/state, sync the
reviewed module, verify a fresh saved plan, apply only that one change, and then
check a no-change plan. The genuine user reply was:

> Yes, apply only that verified change

That approval covers this reconciliation only. It does not authorize a
DevStack rebuild, guest changes, broader Terraform changes or Sprint 3/4 merges.
This is a current operator-input record, not a reconstruction of the missing
original 6 December Terraform prompts tracked by #139/#75.

## Executed safeguards and results

The source was `dev` commit `b3c202e125b819fda54dd64d75277d93ec3c0f09`.
Terraform was 1.17.1 with the locked OpenStack provider 3.4.0. Authentication
used the existing protected cloud profile; no credential values were displayed.

1. Compared reviewed/live sources. The only source difference was the approved
   `image_cache_path` line. Other Terraform files and the dependency lock matched;
   unexpected additional sources/variable files would stop the operation.
2. Confirmed the original state still matched the preliminary review copy.
3. Archived the live module, lock and state privately before syncing the source;
   the backup archive was mode 0600 and was not committed.
4. Synced the reviewed cache-path line and generated a fresh saved plan in the
   actual execution directory, using inputs from its existing state.
5. Parsed the saved plan privately. Applied only if it contained exactly one
   `update` of `openstack_images_image_v2.ubuntu`, with exactly the
   `image_cache_path` attribute changed to `./.terraform/image_cache`. The state
   was checked again before apply; unexpected actions or concurrent changes
   would stop the operation.
6. Applied that exact saved plan: **exit 0**.
7. Verified all managed resource IDs and the image checksum were preserved.
8. Generated the post-apply plan: **exit 0, no changes**.

The normalized Terraform command sequence was:

```sh
terraform plan -input=false -detailed-exitcode -out=APPROVED_PLAN
terraform show -json APPROVED_PLAN
terraform apply -input=false APPROVED_PLAN
terraform plan -input=false -detailed-exitcode -out=POST_APPLY_PLAN
```

`APPROVED_PLAN` and `POST_APPLY_PLAN` stand for private operator paths; raw
plan JSON, state, credentials and private logs are intentionally not published.
Only allowlisted action/attribute summaries were returned to the session.
The reported UTC completion time was `2026-12-08T14:42:45.985910+00:00`.

## Capacity and connectivity observations

The user supplied a fresh Windows `SizeRemaining` of **115,103,051,776 bytes**,
or **107.20 GiB**. This is a user-reported physical-volume reading, not a Linux
virtual-disk measurement. The fresh Windows total size was not supplied.

Read-only SSH checks found 12 vCPUs and 34,013 MiB Linux-visible RAM on Ubuntu,
with 25,134 MiB available at the initial observation. Local Docker runs on the
Kali VM (4 vCPUs, 9,895 MiB visible RAM, 5,292 MiB available at its observation),
not on Windows. Its filesystem had 9,786,982,400 bytes available.

Kali could reach the existing DevStack Swift endpoint, and anonymous GET of the
photo container returned 401. This does not establish authenticated reader
access, Windows/Docker-network connectivity, or the complete application flow.

## Acceptance boundary

- This closes the observed **post-#134 cache-path reconciliation gap** with a
  controlled live apply and a no-change follow-up plan, subject to peer review.
- It does not independently re-run the earlier Swift-container apply evidence.
  #36 acceptance should consider this follow-up together with #131.
- #35 remains open: the live DevStack revision is still
  `1d2fc21b6d234a059956719bb06dc53f03b249be`, while the target is
  `da2f4d73f5ad74fc8ecfbe15bd7e20f6b0982dbb`. A clean-host rebuild has not been
  performed or timed. Existing running services are not proof of that criterion.
- #37 remains open: the real upload API, PostgreSQL/outbox path and runnable
  consumer have not passed one real correlated run. Current catalog endpoints
  are HTTP; the HTTPS reader in #135 correctly refuses that configuration.
  Adapter settings, credential ownership/delivery and HTTPS readiness still need
  coordination under #148/#37.

No guests were booted or rebuilt. No create/delete was planned or applied.
No Sprint 3/4 PR was merged as part of this operation.
