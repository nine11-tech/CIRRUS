# infrastructure/kubernetes/gateway — API gateway (S03-18)

The single HTTP entry point for the CIRRUS API: the Traefik ingress controller that k3s
already ships, behind one Neutron floating IP. Routing, request limits, timeouts and
failover are defined here and tested by `make gateway-check`.

| File | What it is |
| --- | --- |
| [ingress.yaml](ingress.yaml) | Two `Ingress` objects: `/api/v1/{auth,students,notifications}` and `/api/v1/attendance` (separate because of the photo body limit) |
| [middlewares.yaml](middlewares.yaml) | Traefik `Middleware` (body limits) and `ServersTransport` (upstream timeouts) |
| [traefik-config.yaml](traefik-config.yaml) | `HelmChartConfig` for the k3s-bundled Traefik: segment-exact prefixes, entry point timeouts |
| [check/](check/) | The same routes for a Traefik file provider, used by `make gateway-check` |

The three manifests are JSON-flow YAML: each document is a JSON object, and comments sit
only on lines starting with `#`. That lets `make gateway-config` (part of `make validate`,
[manifests.py](../../../scripts/gateway/manifests.py)) parse them exactly. It compares every
setting the gateway relies on with one spec, and rejects unknown or missing keys. Settings
include TLS, ingress class, entry point, routes, limits, buffer memory, timeouts and the
Traefik arguments.

## Decision: floating IP + ingress controller, not Octavia

**Chosen:** a Neutron floating IP on `cirrus-general`, the k3s ServiceLB (klipper-lb) on that
node, and the k3s-bundled Traefik v3.7.15 as ingress controller and API gateway. This is the
fallback the issue allows. Octavia is not used.

Why not Octavia, on this deployment:

- **It is not in the cloud we install.** The S01-13 DevStack spec
  ([local.conf.example](../../devstack/local.conf.example)) enables exactly Keystone, Nova,
  Glance, Neutron (OVN), Swift and Heat. Octavia would be another pinned plugin, with its own
  service users and an image to build, and the plan would need re-validating.
- **It costs memory the host does not have.** The default amphora driver starts one service
  VM per load balancer (two for active/standby), about 1 GiB RAM and 1 vCPU each, plus a
  management network. The OpenStack VM has 34 GiB, the three k3s guests take 18 GiB and the
  headroom is 5 GiB ([single-host-plan.json](../../architecture/single-host-plan.json)).
- **The light option still needs an ingress.** The OVN provider driver needs no amphora, but
  it balances at L4 only: no path rules, no HTTP health checks, no body limits. An ingress
  controller would still do all the routing.
- **It buys no resilience here.** Everything runs on one physical host. A load balancer VM
  in front of three VMs on the same machine removes no single point of failure.
- **It adds a credential to the cluster.** `Service type: LoadBalancer` through Octavia needs
  the OpenStack cloud controller manager in k3s, with Keystone credentials stored as a secret.

Revisit if the cloud grows to several hosts, or if the course requires Octavia itself. The
routes here would stay as they are, with Octavia replacing only the floating IP and ServiceLB.

## Exposure path and placement

```
client ──TLS──▶ floating IP (Neutron) ──▶ cirrus-general:443 (security group: classroom CIDR only)
        ──▶ ServiceLB (klipper-lb, nodes labelled enablelb=true) ──▶ Traefik (kube-system)
        ──▶ Ingress rule by path prefix ──▶ ready endpoints of cirrus-{auth,students,attendance,notifications}
```

- **The gateway sits inside k3s**, as the `traefik` Deployment in `kube-system`. This settles
  the "placement unspecified" box in `apps/web/architecture/functional.drawio`. Keystone stays
  outside Kubernetes. The gateway does not authenticate anyone: each service checks the
  caller itself (S02-04).
- **Recognition has no route.** Its HTTP contract is service-only ("never called by the
  teacher UI"), so `/api/v1/recognition` answers 404 at the gateway.
- **Only one node publishes ports 80/443.** k3s ServiceLB runs on every node unless some
  node carries the label. Label only `cirrus-general`, which also holds the floating IP:
  `kubectl label node cirrus-general svccontroller.k3s.cattle.io/enablelb=true`.
- **No host names.** One floating IP, one entry point, routing by path, as the HTTP contracts
  define it (`servers[0].url` in `contracts/http/v1/*.openapi.json`).

## What the gateway enforces

| Concern | Setting | Why |
| --- | --- | --- |
| Routing | `pathType: Prefix` per contract prefix, plus `strictprefixmatching=true` | Kubernetes defines Prefix by path segment. Traefik matches plain string prefixes unless told otherwise, so `/api/v1/authx` would reach auth |
| Body size | 1 MiB on JSON APIs, 10 MiB on attendance (`buffering`) | Refused with 413 at the edge, before a service reads it. The 10 MiB photo limit is provisional: keep it equal to the S02-08 upload validation |
| Client timeouts | `readTimeout` 120 s, `idleTimeout` 180 s on the entry points | Room for a 10 MiB photo on a slow classroom uplink, without holding idle connections for ever |
| Upstream timeouts | `ServersTransport` `dialTimeout` 5 s, `responseHeaderTimeout` 30 s | A hung pod gives the client a 504, not a hang |
| Health | Traefik sends only to *ready* endpoints, so the chart's readiness probes decide | Pods that fail readiness, or are deleted, leave the pool without a gateway change |
| No retry | No retry middleware, and the validator rejects one | Traefik cannot limit a retry to safe methods on an Ingress, and a replayed public write (an upload, a review) is not proven safe by an `Idempotency-Key` alone. Readiness plus the endpoint update carry failover. In the check, stopping a backend under about 20 requests/s costs a handful of failed requests (1–12 in four runs), all within 0.63 s |
| Load balancing | Traefik round-robin over the endpoints of each Service | Traefik dials the pod IPs directly, not the ClusterIP, so the spread is even per request |

## What the other pieces must provide

**Integration owner: S03-21** (real Helm deploy of all services + gateway, R5, support R3),
which depends on S03-11, S03-18 and S03-20. Its validation gate:

1. the chart renders these objects (behind `services.<name>.ingress`) with Middleware
   references built from `.Release.Namespace`;
2. each public Service carries the ServersTransport annotation;
3. each public Deployment has a readiness probe;
4. `make gateway-config` passes on the rendered output;
5. on the real cluster, the same checks as `make gateway-check` pass through the floating IP:
   routing and 404s, an even spread over two replicas of one service, and bounded failures
   with one pod deleted under load.

Open items for the pieces S03-21 brings together (as of PR #120's review):

- **S03-11 (Helm chart):** the chart's Services `cirrus-auth`, `cirrus-students`,
  `cirrus-attendance` and `cirrus-notifications`, each with a port named `http`, in the
  namespace `cirrus`. The Middleware references (`cirrus-<name>@kubernetescrd`) include the
  namespace, so a template must build them from `.Release.Namespace`. The pods need
  readiness probes: the chart leaves `probes: {}` empty for now, and without a probe a pod
  counts as ready as soon as it starts. Each Service should carry
  `traefik.ingress.kubernetes.io/service.serverstransport: <namespace>-api-transport@kubernetescrd`.
  The chart reserves `services.<name>.ingress` for this issue. It can template these files
  as they are, because the names are the only coupling.
- **S03-17 (TLS):** the certificate (a `tls` secret on the Ingresses, or the default
  `TLSStore`) and refusing plain HTTP on :80. The routes already use `websecure` with
  `router.tls: "true"`. Until a certificate exists, Traefik serves its default self-signed one.
- **R2, Terraform:** S02-16 deliberately creates no router, external network attachment or
  floating IP, and opens only SSH. Exposure needs a router to the external network, a
  floating IP on `cirrus-general`'s port, and one TCP/443 ingress rule from the classroom
  CIDR. This is not in this change.

## `make gateway-check`

[gateway_check.py](../../../scripts/gateway/gateway_check.py) starts, on a private Docker
network with no outside access, two [sample backends](../../../scripts/gateway/sample_backend.py)
(`a` and `b`, which report who answered) and the pinned Traefik with [check/](check/). The
backends run on the pinned Python image. Then [probe.py](../../../scripts/gateway/probe.py)
sends traffic from a container on the same network:

1. **ready:** the gateway answers `/ping` and has reached both backends.
2. **routing:** every public prefix answers through its own rule, with the path unchanged.
   Unknown paths, look-alikes (`/api/v1/authx`), the internal recognition prefix and `/healthz`
   get the gateway's 404, and no backend sees them. Exactly 1 MiB passes the API limit and
   1 MiB + 1 gets 413. On attendance, 10 MiB passes and 10 MiB + 1 gets 413. A backend that
   answers too slowly gives a 504 at the response timeout.
3. **distribution:** 200 requests, each backend gets 40–60 % of them.
4. **failover:** steady load (about 20 requests/s). After 3 s, `docker stop` on backend b.
   Failed requests are counted. With no retry, round robin keeps sending half the requests
   to b until the health check removes it, so the allowed count follows the measured load:
   half the request rate × 2.5 s (1 s interval + 0.5 s timeout + margin) + 5, about 30 at
   20 requests/s. A fixed cap failed a faster CI runner (21 against 20). The failures must all fall within 5 s of b's last
   answer, and at least 100 requests after that must all succeed on a. There is no retry,
   so every failed request counts.
5. **rejoin:** steady load, then `docker start` on b. The probe also polls b's `/healthz`
   directly. Once b is up, the gateway must send it traffic within 3 s (the health check
   runs every second), and 200 requests are then even again. The time Docker takes to start
   the container is not counted. If the direct health answer was never seen, the timing
   is unavailable and the phase fails, never reporting 0 s.

All containers are read-only, run without capabilities as uid 65534 with memory limits, and
carry a random `cirrus-gw-<id>` prefix. They are removed afterwards, also on failure. The
check's config differs from the Kubernetes one in three places, on purpose:

- an active health check stands in for readiness probes;
- each router sets `X-Cirrus-Route`, so the probe can see which rule matched;
- the response timeout is 5 s, so the check stays short;
- the dial timeout is 1 s instead of 5 s. A stopped container's name stops resolving at once
  on a Docker network, so a dial there fails fast anyway. In Kubernetes a dial goes to a pod
  IP that may only time out, and 5 s keeps a slow node from failing healthy requests.

`make gateway-config` keeps the two in step with each other and with the HTTP contracts,
including these differences. `tests/test_gateway.py` checks that it rejects each change a
review found surviving: TLS off, another ingress class, more buffer memory, a retry, another
dial timeout, and strict prefix matching removed or commented out.

**What is proven where:** `make gateway-check` proves the Traefik behaviour (routing
semantics, limits, timeouts, balancing, failover and rejoin) on the exact Traefik version
k3s ships. The Kubernetes objects are checked offline against that config. Applying them to
a real k3s, the floating IP path and TLS are left for the real deploy (S03-21) and S03-17.
