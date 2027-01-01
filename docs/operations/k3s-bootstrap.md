# S03-12 — k3s bootstrap on planned Nova guests

R2 owns guest bootstrap, supported by R5. S03-12 validates it with simulated Nova
outputs; S03-20 owns the real Heat stack, Ready-node proof, teardown and redeploy.

## Validate a plan without deploying

```sh
python3 -B scripts/bootstrap/k3s_plan.py tests/fixtures/k3s/nova-valid.json
python3 -m unittest tests.test_k3s_bootstrap -v
```

The inventory has `heat_outputs` with the seven S02-03 output keys, plus three
`servers` records. Each record contains `id`, `name`, `status`, `ram_mib`, `vcpus`.
For a live inventory, normalize Heat output-key/output-value records into that
mapping, resolve each Nova server ID and its flavor, and obtain RAM/vCPU values
from the actual flavor. Verify fixed IPs on the Terraform network independently.
The planner validates this supplied data; it does not query Nova or verify the
network binding itself. The committed example uses synthetic IDs and addresses.

The planner rejects inactive guests, duplicate names/addresses, unsafe node names,
non-RFC1918 IPv4 and any mismatch against 4096/6144/8192 MiB and 2/2/4 vCPUs. A
test ties these values to the S01-16 architecture file. Addresses and the control
URL are derived from Heat outputs. k3s comes from `infrastructure/versions.toml`;
its current `candidate` status is retained in the plan, not silently promoted.

Control is tainted `CriticalAddonsOnly=true:NoExecute` and uses mode-0600
kubeconfig. Workers use the release chart's `cirrus.nine11.tech/pool=general`
and `cirrus.nine11.tech/pool=recognition` labels. Recognition is tainted with
`cirrus.nine11.tech/pool=recognition:NoSchedule`; the chart tolerates this on
recognition workloads. Control has no application pool label. Bundled Traefik
and ServiceLB stay enabled for the S03-18 gateway. Only the general worker gets
`svccontroller.k3s.cattle.io/enablelb=true`, selecting it for ServiceLB at join.
One server
uses k3s's default datastore; no control-plane high availability is claimed.

## Explicit node installation, after live prerequisites pass

Use this only on the matching Nova guest, not on the Ubuntu DevStack host.
Refresh physical storage/readiness, resolve the candidate version/image approvals,
verify routing, DNS and required security-group paths first. The S02-16 network
currently has neither a router nor guest egress; the bootstrap does not add them.
Allow required API, overlay and kubelet traffic according to the documented k3s
network requirements; do not expose overlay or API ports to the public internet.

1. Download the exact pinned amd64 k3s release binary separately. Verify its
   checksum against the trusted release checksum manifest and provenance. Pass
   that expected SHA-256, not merely a digest calculated from untrusted bytes.
   No floating installer or network download is executed by this script.
2. Stage that binary and the verified inventory privately on the guest. Ensure
   `br_netfilter` and `overlay`, systemd, iptables and k3s's documented OS
   prerequisites are available. For real installation, the script checks visible
   RAM (within 5% of the declared nominal flavor) and exact guest vCPU count.
3. Bootstrap the control guest with the explicit command below. Privately obtain
   the secure join token from `/var/lib/rancher/k3s/server/node-token`. Transfer it
   to each worker's `/etc/rancher/k3s/join-token`, owned by root with mode `0600`.
   Verify the secure token's CA hash through a trusted channel. Never put its
   contents in an inventory, shell argument, output bundle or Git.
4. Run the worker command on the appropriate guest. `--apply-node` performs local
   system changes only; it does not SSH, create guests or distribute tokens.

```sh
# On the control Nova guest, with independently verified staged binary/checksum:
sudo python3 scripts/bootstrap/k3s_plan.py /protected/nova.json \
  --apply-node control --binary /protected/k3s --binary-sha256 "$K3S_EXPECTED_SHA256"

# On the general worker; use recognition_worker on the recognition guest:
sudo python3 scripts/bootstrap/k3s_plan.py /protected/nova.json \
  --apply-node general_worker --binary /protected/k3s --binary-sha256 "$K3S_EXPECTED_SHA256"
```

The bootstrap refuses an incorrect binary hash/version, unmanaged existing
configuration or standalone binary, changed node identity, symlinked destinations and unsafe/missing
worker token files. It atomically writes only its binary, config, unit and
ownership marker. The validated identity marker is written first, before any
installation files, so an interrupted first install can be retried as managed.
The marker records `activation_pending=true` before installation and clears it
only after reload/enable/start-or-restart and the final active check succeed.
Retries with pending activation reload and restart even when file contents are
unchanged. Older identity-only markers are treated as pending once, preserving
recovery from failures under the previous format. Identity checks still reject
other nodes, malformed state and unsupported marker fields.
Matching content is retained and starts without a restart;
changed content triggers daemon reload and service restart. Failures return a
nonzero result; retry the same managed node to recover. Partial installation can
leave staged files if a system command fails; this is not a transactional rollback.
The systemd unit loads both required kernel modules before starting k3s.
It uses `Type=simple`: service activity is not a readiness signal; the NodeList
health gate below remains mandatory. The 95% visible-RAM lower bound is unchanged;
confirm it on the real 4 GiB guest in S03-20 before considering a budget change.

The pool-selector regression uses the actual release chart when it is present.
When the chart is absent (including after revert PR #144), it uses a verbatim pools-section snapshot from reviewed
revision `259d84b380ec3df4c222ea97ff74eae55c7218a9`, with provenance in the fixture.

The root/config destinations are fixed in normal CLI execution. The Python
function's alternate root and injected command runner exist for isolated tests.
The tests do not execute a k3s binary or host systemctl.

## Host and node fixes found on the S03 DevStack

The S03 cluster for candidate Y (#57, December 31, 2026) needed three changes by hand before
its images pulled and its clocks agreed. They are not made by this bootstrap or by Heat. Make
them again on any new cluster on the same kind of host, and record each one with its rollback.
@khalidfaqir found and applied them; the values here are placeholders.

**1. MTU routes on the DevStack host (required, not persistent).**
- **Why:** the host's outer NAT (VMware) sends full 1500-byte packets without the DF bit,
  whatever MSS the guest asks for. The guest network's MTU is 1442, and OVN doesn't fragment,
  so any reply that fills a full packet is dropped. Image pulls (KEDA) and sign-ins stall at
  random ([#57](https://github.com/nine11-tech/CIRRUS/issues/57#issuecomment-8262336732)).
  A host route with `mtu 1442` makes the host fragment those packets on `br-ex`
  ([fix and results](https://github.com/nine11-tech/CIRRUS/issues/57#issuecomment-8262681379)).
- **How**, on the DevStack host as root, for the router's external IP, and again for the
  gateway floating IP once it is attached (a guest with a floating IP sends from it):

  ```sh
  ip route get <router external IP>      # must show "dev br-ex": the host routes this traffic
  ip route add <router external IP>/32 dev br-ex src <br-ex address> mtu 1442
  ip route add <gateway floating IP>/32 dev br-ex src <br-ex address> mtu 1442
  ip route show dev br-ex | grep 'mtu 1442'
  ```
- **Not persistent:** a DevStack reboot drops both routes. Add them again first, before
  anything else runs.
- **Rollback:** `ip route del <IP>/32` for each route.

**2. DNS timeouts on the two workers.**
- **Why:** the first lookup through the host's NAT resolver can take up to about 9 s. With the
  default resolver timeout, pulls failed on lookups (`Try again`).
- **How:** on the general and recognition workers, before the first image pull,
  `/etc/resolv.conf` becomes a static copy of the systemd-resolved stub with
  `options timeout:15 attempts:3` added. The stub's cache is kept. The control node keeps the
  stub symlink, because it pulls only bundled images.
- **Check:** `grep '^options' /etc/resolv.conf` shows `timeout:15 attempts:3`.
- **Rollback:** `ln -sf ../run/systemd/resolve/stub-resolv.conf /etc/resolv.conf`.

**3. Time sync on all three nodes.**
- **Why:** the node clocks had drifted from the operator's by minutes, and the evidence times
  must agree ([#58](https://github.com/nine11-tech/CIRRUS/issues/58#issuecomment-8267054559)).
- **How:** `/etc/systemd/timesyncd.conf.d/cirrus-s03.conf` with `[Time]` and
  `PollIntervalMaxSec=64`, then `systemctl restart systemd-timesyncd`. Do it before the
  install, while nothing runs on the cluster.
- **Check:** on each node, `timedatectl show -p NTPSynchronized` gives `yes`, and the node is
  within 1 s of the operator's machine.
- **Rollback:** remove the file and restart `systemd-timesyncd`.

**Not part of the fix:** a ghcr.io `hosts.toml` (`Connection: close`) was also installed on the
three nodes before k3s started. It did not fix the stalls (the MTU route did), and it is
recorded as unproven. Don't install it on a new cluster unless a run shows it is needed.

The network rules of the run (the router and floating IP allowlist on the host, the security
group and the 443 rules) are in #57 and in
[checkpoint2-deploy.md](checkpoint2-deploy.md), step 5 ("The client path"). The list of what to
remove after the defense is on
[#57](https://github.com/nine11-tech/CIRRUS/issues/57#issuecomment-8285828249).

## Health and acceptance

Collect `sudo k3s kubectl get nodes -o json` from the control guest after all three
nodes join. Keep kubeconfig/token material private and provide the NodeList as:

```sh
python3 scripts/bootstrap/k3s_plan.py /protected/nova.json --health /protected/nodes.json
```

The health checker requires exactly the three planned names, Ready=True, the
selected kubelet version, and no reported pressure. It validates the response
supplied by the operator; service `is-active` alone does not prove cluster health.
Live routing, scheduling, workload capacity, deployment and recovery evidence are
S03-20 acceptance work. S03-12 fixture tests demonstrate only these script paths.

Sources: [k3s configuration](https://docs.k3s.io/installation/configuration),
[server options](https://docs.k3s.io/cli/server),
[agent options](https://docs.k3s.io/cli/agent),
[requirements](https://docs.k3s.io/installation/requirements),
[secure tokens](https://docs.k3s.io/cli/token).
