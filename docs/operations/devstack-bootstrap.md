# DevStack bootstrap

The bootstrap helper uses the six-service S01-13 configuration and the immutable
DevStack and Heat commits in `infrastructure/devstack/revisions.env`. It renders a
private `local.conf`, validates the rendered settings, safely checks out DevStack,
and invokes `stack.sh` as the regular DevStack user. Local command tests do not
install OpenStack or prove a working deployment; live evidence belongs to S02-17.

## Before running

Use only the designated disposable Ubuntu VM/host. DevStack changes host services
and networking and is not intended for a daily-use machine. Never run `stack.sh`
as root. The account must be a regular user with passwordless sudo. Confirm the
approved CPU/RAM budget and measured physically backed storage first.

The immutable commits and six-service template must pass the offline validator.
The current VM and local image must also be approved for deployment; do not treat
this PR's tests as evidence of a live install.

## Validate without changing the host

Set `DEVSTACK_DIR` to an absolute path owned by the regular DevStack user and
provide the guest's reachable IPv4 address. Revision values are read from the
committed `revisions.env`; optional environment overrides are accepted only when
they exactly match those reviewed pins. Enter a newly generated alphanumeric
admin secret without placing it in shell history:

```sh
export DEVSTACK_DIR="$HOME/devstack"
export HOST_IP='<guest-ipv4-address>'
read -rsp 'Generated DevStack admin password: ' ADMIN_PASSWORD
printf '\n'
export ADMIN_PASSWORD
python3 scripts/checks/devstack_config.py
make devstack-bootstrap-check
```

The check performs no clone, sudo or installation. It validates both the committed
secret-free template and the generated configuration. The admin password must be
16–128 ASCII letters or digits. Do not reuse a personal or production credential.

## Install and rerun behavior

Only after the host, image and budget are approved, run `make devstack-bootstrap`
as the regular DevStack user. The helper refuses root, an unexpected repository
origin, dirty checkout contents, a different existing `local.conf`, and stale
completion pins. A fresh clone checks out its exact commit before testing checkout
cleanliness. Existing clean checkouts are checked before changing revisions. The
helper does not overwrite local configuration or rebuild an installation
automatically.

The generated `local.conf`, completion record and install log are mode `0600`.
The admin password is removed from the child environment, redacted from the saved
log before output reaches disk, and omitted from completion state and diagnostics.
Streaming redaction uses bounded memory and also protects interrupted runs.
The log is written as
`stack.sh` runs; failures report its path. A successful matching rerun skips
`stack.sh`.

After a real deployment, capture service health and readiness evidence under the
live deployment task. Stub tests and a successful bootstrap process alone are not
proof that all six services work.
