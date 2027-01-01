# CIRRUS: how to reproduce the OpenStack development environment

**Audience:** a teammate preparing a dedicated, disposable Ubuntu host or VM.
**Status:** proposed runbook, based on the repository at the reviewed Sprint 2
baseline and the existing in-place cloud. The exact pinned bootstrap has **not
yet been validated or timed on a clean host**. An independent clean installation
is required before this can be called a tested reproduction. Issue #35 may
only be accepted with this gap recorded as a deviation if its owner agrees;
the clean-rebuild acceptance criterion itself remains unpassed. The timed clean
installation and Nova reboot-regression follow-up is [#164](https://github.com/nine11-tech/CIRRUS/issues/164)
(R2 owner; Sprint 3 proposed, pending scheduling, before #79).

## 1. What this installs

DevStack installs a single-host OpenStack development cloud. The CIRRUS template
explicitly enables Keystone (identity), Nova (compute), Neutron (network),
Glance (images), Swift (object storage), and Heat (orchestration). It enables
placement/OVN as supporting services and sets Swift to one replica. One replica
is suitable for this lab, not high availability. Inspect the actual resulting
services; do not infer the full set from the template, since DevStack defaults
and plugins also affect the result.

DevStack makes substantial host and network changes. Use a dedicated disposable
environment on a trusted isolated network, not a daily-use or production host.
These instructions **must not be run on Khalid's existing working Ubuntu VM**
without a separately reviewed recovery plan and explicit authorization.

The reference in-place cloud was assembled differently: Swift and Heat were
added to an existing DevStack deployment, and its DevStack revision differs
from the reviewed pin. It has demonstrated a small tenant boot, but is not
evidence that the following clean-bootstrap path works. The custom Agent AI
panel and pre-existing guests are not installed by this guide.

## 2. Prepare the host

Use a clean Ubuntu 24.04 LTS x86-64 installation with internet access and a
non-root user that can run passwordless sudo. Follow your institution's rules
for granting and later removing that access. Do not share admin secrets. Run
the following checks as the intended DevStack user:

```bash
id -u
sudo -n true && printf 'passwordless sudo: OK\n'
git --version
python3 --version
make --version
ip -4 address
df -h /opt
```

`id -u` must not return `0`. Install missing Git, Python 3, make and sudo using
the distribution's package manager. Pick the VM/host's reachable IPv4 address
from `ip -4 address`; don't copy someone else's address. Confirm the host's
network and virtualization settings with its owner.

For the CIRRUS single-PC plan, the checked-in readiness profile calls for at
least **12 vCPUs**, **32,768 MiB Linux-visible RAM**, and **100 GiB effective
physical-backed free disk**, plus its explicit memory reservations and 15%
headroom. The proposed VMware allocation was 34 GiB / 12 vCPU. The 100 GiB disk
value is no longer the capacity gate: before each heavy operation (DevStack
rebuild, image upload, VM snapshot, Kafka, PostgreSQL or model workload, live
checkpoint run), apply the
[S01-18 storage capacity rule](../sprints/S01-18-integration-coordination.md#storage-capacity-rule).
Proceed only if physical free bytes cover the operation's estimated growth plus
a 20 GiB reserve and rollback headroom, and record the reading and decision in
the run evidence. Read-only work is exempt. Virtual disk free space alone is not
proof of physical free space: on Windows, check
`Get-Volume -DriveLetter C | Select-Object SizeRemaining` on the drive that
actually stores the VM. Check nested virtualization with the project's readiness
probe and perform the KVM usability test; CPU flags alone are insufficient.
If any other requirement fails, stop and resolve it.

## 3. Get the reviewed project configuration

Use a trusted project checkout and record the exact project commit that the team
has approved. In that checkout, inspect—not edit—the pins:

```bash
git rev-parse HEAD
cat infrastructure/devstack/revisions.env
python3 scripts/checks/devstack_config.py
```

At the reviewed baseline, the file pins DevStack to
`da2f4d73f5ad74fc8ecfbe15bd7e20f6b0982dbb` and Heat to
`93d92b631af81b93b539af8c3366769f77f3c7ab`. If a later team-approved commit
changes these, record and use that commit's reviewed pins rather than silently
mixing versions. The template is
`infrastructure/devstack/local.conf.example`; the bootstrap helper renders the
private `local.conf` from it. Swift's four service components and the pinned
Heat plugin are explicitly listed there.

The DevStack and Heat pins alone do not freeze every OS package, dependency,
image or upstream service revision downloaded during installation. Save the
source, package and image versions required by the team's evidence policy;
do not claim bit-for-bit reproducibility from these two pins alone.

## 4. Validate the installation settings

From the project checkout **on the dedicated clean host**, in Bash as the
non-root DevStack user, choose an absolute, new path for the DevStack checkout
that does not overlap existing data. Substitute the host's own address:

```bash
export DEVSTACK_DIR=/opt/stack/devstack
export HOST_IP='<REPLACE_WITH_THIS_HOST_IPV4>'
read -rsp 'Generated DevStack admin password: ' ADMIN_PASSWORD
printf '\n'
export ADMIN_PASSWORD
python3 scripts/checks/devstack_config.py
make devstack-bootstrap-check
```

Enter a newly generated **16–128 character alphanumeric** lab password. The
check validates the pins, host IP, secret format and rendered template without
cloning or installing. It does not prove network availability or that the live
installation will work. Never put `ADMIN_PASSWORD`, `local.conf`, credentials,
Terraform state or raw logs into Git, issue comments or chat. `DEVSTACK_DIR`
must be writable by the chosen non-root user; the helper refuses an unexpected
existing checkout, conflicting configuration and root execution.

## 5. Install and time the clean run

Only the operator of the disposable target should start this step. Record the
start time, exact checkout commit, host profile and readiness evidence. With
the settings from step 4 still in the same shell:

```bash
date -u '+start_utc=%Y-%m-%dT%H:%M:%SZ'
time -p make devstack-bootstrap
task_bootstrap_exit=$?
date -u '+end_utc=%Y-%m-%dT%H:%M:%SZ'
printf 'bootstrap_exit=%s\n' "$task_bootstrap_exit"
```

Record elapsed time, exit status and any failures/retries. The helper clones or
checks the expected repository, writes a protected `local.conf`, runs
`stack.sh`, and records a protected completion marker. Its output points to a
private install log. Check the status before calling it successful; a completed
matching marker makes a subsequent invocation skip installation, so a skipped
run is **not** evidence of a clean rebuild. On failure stop, preserve sanitized
diagnostics and investigate; don't run destructive cleanup commands blindly.
After the operation, remove the password from the shell environment:

```bash
unset ADMIN_PASSWORD
```

## 6. Verify the six services and a tenant boot

Authenticate locally using the protected DevStack OpenRC or approved project
credentials. Avoid printing token values and do not publish credentials. From
the approved environment, use read-only API queries such as:

```bash
openstack token issue -f value -c expires
openstack compute service list
openstack network agent list
openstack image list
openstack container list
openstack stack list
```

Record only a sanitized summary: Nova status/state, Neutron agent alive/enabled,
image and container counts, and whether Keystone and Heat queries succeeded.
An API query alone does not prove the full functionality or health of a service.
`openstack stack list` requires the Heat client
plugin; if it is absent, use an existing compatible SDK or install the approved
client in the approved environment. Record an unavailable command as such,
not as a passing Heat check. For Swift, verify a disposable synthetic object
can be written and read and that anonymous access is denied. For Heat, verify
the engine and an explicitly disposable test stack if authorized. Clean up only
the resources created for the test.

Boot a clearly identified disposable tenant instance using an approved test
image, flavor and network, and record its ACTIVE state, console/DHCP evidence,
and cleanup. The previous successful CirrOS test was on the existing in-place
cloud and must not be reused as proof for a new clean installation. Verify
nested KVM and the guest's actual boot, not just the Nova API response. Do not
claim the production application, Ubuntu guest image, egress or Kubernetes
works unless each has been separately tested.

### Nova startup ordering observed on the existing cloud

On 6 December the existing cloud needed the following systemd drop-in at
`/etc/systemd/system/devstack@n-cpu.service.d/10-retry-keystone.conf`:

```ini
[Unit]
Wants=network-online.target
After=network-online.target devstack@keystone.service

[Service]
Restart=on-failure
RestartSec=15s
```

This is a documented mitigation, not an unconditional install step: confirm
that these unit names exist on the target and review the local configuration
before applying it. If approved, use `systemctl daemon-reload` after adding the
drop-in and verify it with `systemd-analyze verify` and `systemctl cat`.
Ordering does not establish API readiness; retry provides recovery. A reboot
regression test has not yet established that the mitigation survives and works
after reboot. Perform that test only on a disposable target and record results.

The existing cloud's DevStack checkout was observed at
`1d2fc21b6d234a059956719bb06dc53f03b249be` on 10 December; its staged Heat
checkout was at `93d92b631af81b93b539af8c3366769f77f3c7ab`. These are
observations, not replacement pins: the clean procedure above uses the reviewed
repository pins. Recheck both before collecting live acceptance evidence.

For #35, the evidence must link the clean-target identity, reviewed project and
DevStack/Heat revisions, physical readiness, start/end and elapsed time, result
of each of the six service checks, tenant boot and test-resource cleanup. Keep
raw sensitive logs protected; publish sanitized results only. Have a teammate
review the evidence before changing the issue or project-board status.

## 7. What comes next

Terraform's private Swift containers and network/image modules are separate
tasks; follow their reviewed operations guides and inspect plans before applying.
An OpenStack installation alone does not prove the CIRRUS upload → Swift → Kafka
→ worker workflow. HTTPS termination, scoped credentials, the application
deployment and end-to-end acceptance have separate reviewed gates.

## Sources

- [DevStack 2026.1 installation and dedicated-host guidance](https://docs.openstack.org/devstack/2026.1/)
- [DevStack 2026.1 configuration and Swift services](https://docs.openstack.org/devstack/2026.1/configuration.html)
- [Heat 2026.1 DevStack plugin guidance](https://docs.openstack.org/heat/2026.1/getting_started/on_devstack.html)
- Repository: `docs/operations/devstack-bootstrap.md`,
  `infrastructure/devstack/revisions.env`, and S02-17 evidence under
  `docs/evidence/sprint-2/`.
