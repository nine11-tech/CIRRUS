# DevStack bootstrap

The bootstrap helper validates its inputs, checks out exact DevStack and Heat
commits, renders a private `local.conf`, and invokes `stack.sh` as the regular
DevStack user. Its unit tests use a command stub; they do not install OpenStack
or prove that a real deployment works.

## Before running

Use only the designated, disposable Ubuntu VM/host for DevStack. DevStack changes
host services and networking and is not intended for a daily-use machine. Never
run `stack.sh` as root. The account must be a regular user with passwordless sudo
available for the commands DevStack requires. Ensure the selected data directory
has enough measured, physically backed storage and that the VM has the approved
CPU/RAM budget.

Do not run this installer until the DevStack and Heat commit pins, local image,
and configuration are approved by their owning tasks. S01-06/S01-13 and the
remaining S01-18 budget approval are prerequisites for a real deployment. Do not
substitute a branch name or guessed commit for either SHA.

## Validate configuration without changing the host

From the repository root, set `DEVSTACK_DIR` to an absolute path owned by the
regular DevStack user, and provide the two reviewed 40-character lowercase commit
SHAs and the guest's reachable IPv4 address. Enter the generated alphanumeric
admin secret without putting it in shell history:

```sh
export DEVSTACK_DIR="$HOME/devstack"
export DEVSTACK_REVISION='<approved-40-character-devstack-sha>'
export HEAT_REVISION='<approved-40-character-heat-sha>'
export HOST_IP='<guest-ipv4-address>'
read -rsp 'Generated DevStack admin password: ' ADMIN_PASSWORD
printf '\n'
export ADMIN_PASSWORD
make devstack-bootstrap-check
```

The check validates values and template structure only; it performs no clone,
sudo, or install. The admin password must be 16-128 ASCII letters/digits. Avoid
reusing a personal or production credential.

## Install and rerun behavior

Only after all prerequisites are approved, run `make devstack-bootstrap` as the
regular DevStack user. The helper refuses root, unexpected repository origins,
dirty checkout contents, different existing `local.conf`, and stale bootstrap
pins. It does not overwrite an existing configuration. The generated `local.conf`
and pin-only completion record are mode `0600`; the password is not stored in the
record or passed as an environment variable to `stack.sh` (DevStack reads it from
`local.conf`). A successful matching rerun skips `stack.sh`.

If the install fails, inspect the host and DevStack logs before retrying. The
helper deliberately does not attempt an automatic cleanup or destructive rebuild.
Do not report a real deployment as complete based on the stub tests; capture the
actual VM/service health evidence under the real-deployment task.
