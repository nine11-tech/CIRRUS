# infrastructure/kubernetes/gateway — API gateway (S03-18)

The single HTTP entry point for the CIRRUS API: the Traefik ingress controller that k3s
already ships, behind one Neutron floating IP. Routing, request limits, timeouts and
failover are defined here and tested by `make gateway-check`.

| File | What it is |
| --- | --- |
| [ingress.yaml](ingress.yaml) | Two `Ingress` objects: `/api/v1/{auth,students,notifications}` and `/api/v1/attendance` (separate because of the photo body limit) |
| [ingressroutes.yaml](ingressroutes.yaml) | Three Traefik `IngressRoute` objects for routes that also need a method: Recognition reads (GET only), the Keystone token API (POST and DELETE only) and the teacher UI's files at `/` (GET and HEAD only) |
| [middlewares.yaml](middlewares.yaml) | Traefik `Middleware` (body limits) and `ServersTransport` (upstream timeouts; TLS to Keystone) |
| [traefik-config.yaml](traefik-config.yaml) | `HelmChartConfig` for the k3s-bundled Traefik: segment-exact prefixes, ExternalName services, entry point timeouts |
| [tlsstore.yaml](tlsstore.yaml) | S03-17: the default `TLSStore`, whose certificate is the deployer's Secret `cirrus-gateway-tls` (by name; the Secret is never in git) |
| [check/](check/) | The same routes for a Traefik file provider, used by `make gateway-check` |
| [check-tls/](check-tls/) | S03-17: websecure on :443 only, one TLS route and the default store, used by `make gateway-tls-check` |

The five manifests are JSON-flow YAML: each document is a JSON object, and comments sit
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
        ──▶ IngressRoute, GET /api/v1/recognition/{jobs,jobs/…,results/…} ──▶ cirrus-recognition-api
        ──▶ IngressRoute, POST|DELETE /identity/v3/auth/tokens ──TLS──▶ Keystone on DevStack (cirrus-keystone)
        ──▶ IngressRoute, GET|HEAD /, /index.html, /assets/<file> ──▶ ready endpoints of cirrus-teacher-web
```

- **The gateway sits inside k3s**, as the `traefik` Deployment in `kube-system`. This settles
  the "placement unspecified" box in `apps/web/architecture/functional.drawio`. Keystone stays
  outside Kubernetes. The gateway does not authenticate anyone: each service checks the
  caller itself (S02-04).
- **Recognition is read-only from outside.** The contract's `GET /jobs`, `GET /jobs/{job_id}`
  and `GET /results/{result_id}` (`recognition.read`, teacher, admin or worker) are routed, so
  the teacher UI can show stored outcomes. `POST /jobs` is service-only and is not routed;
  neither is any other method or path under `/api/v1/recognition`. `/jobs/{job_id}` and
  `/results/{result_id}` match exactly one segment in the contract's `Id` syntax
  (`contracts/common/v1.json`, translated for Traefik's RE2 regexp by `make gateway-config`),
  so `/jobs/a/b`, `/jobs/` and malformed IDs get the gateway's 404 too. The service would
  answer those with 400, but only after authenticating the caller. An Ingress cannot match a
  method, so this is an `IngressRoute`. The service still authorizes every request itself.
- **Keystone: the token API only.** The teacher UI signs in with `POST
  /identity/v3/auth/tokens` and revokes with `DELETE` on the same path (logout, and a token
  that carries both teacher and admin). Both go through the gateway, so the UI stays
  same-origin. `X-Auth-Token` and `X-Subject-Token` pass through unchanged in both
  directions. Every other Keystone method and path answers 404 at the gateway, including
  `GET` and `HEAD` on the token path (validation, for services only) and the rest of
  `/identity/v3`. Traefik reaches Keystone over TLS and verifies it against the DevStack CA.
- **The teacher UI at `/`, its files only.** The browser loads the REST build of `apps/web`
  (S03-24, [infrastructure/docker/teacher-web](../../docker/teacher-web/README.md)) from the
  same origin as the API, so it calls `/api/v1` and `/identity/v3` without CORS and the
  REST entry's same-origin rule holds. `GET` and `HEAD` reach `cirrus-teacher-web` on `/`,
  `/index.html` and one level of `/assets/<file>`, Vite's content-hashed files, in the
  pattern `make web-image` checks every built file against. Every other path, including
  `/mockServiceWorker.js`, `/healthz` and anything deeper under `/assets/`, gets the
  gateway's 404; any other method there gets 404 too. The `/api/v1` and `/identity/v3` routes
  are unchanged, and no UI rule can match under them. The server itself also allows only
  `GET` and `HEAD` and sets the page's Content-Security-Policy.
- **Only one node publishes ports 80/443.** k3s ServiceLB runs on every node unless some
  node carries the label. Label only `cirrus-general`, which also holds the floating IP:
  `kubectl label node cirrus-general svccontroller.k3s.cattle.io/enablelb=true`.
- **No host-based routing.** One floating IP, one entry point, routing by path, as the HTTP
  contracts define it (`servers[0].url` in `contracts/http/v1/*.openapi.json`). Clients open
  the gateway by its floating IP: the gateway CA is IP-only (S03-17), so no host name is in
  any certificate.

## What the gateway enforces

| Concern | Setting | Why |
| --- | --- | --- |
| Routing | `pathType: Prefix` per contract prefix, plus `strictprefixmatching=true` | Kubernetes defines Prefix by path segment. Traefik matches plain string prefixes unless told otherwise, so `/api/v1/authx` would reach auth |
| Methods | `IngressRoute` rules `Method(...) && Path(...)` for Recognition (GET), the Keystone token path (POST, DELETE) and the teacher UI (GET, HEAD; Traefik's `Method(GET)` does not match `HEAD`) | Only the operations the UI needs are reachable. The rules match exact paths, or one ID segment with `PathRegexp`, since strict prefix matching applies to Ingress objects only |
| Body size | 1 MiB on JSON APIs, 10 MiB + 64 KiB on attendance (`buffering`) | Refused with 413 at the edge, before a service reads it. The upload endpoint takes a 10 MiB photo in a multipart body of up to 10 MiB + 64 KiB (`MAX_PHOTO_BYTES` + `MAX_MULTIPART_OVERHEAD`); `make gateway-config` reads both from `services/attendance` and fails if the gateway drifts |
| Client timeouts | `readTimeout` 120 s, `idleTimeout` 180 s on the entry points | Room for a 10 MiB photo on a slow classroom uplink, without holding idle connections for ever |
| Upstream timeouts | `ServersTransport` `dialTimeout` 5 s, `responseHeaderTimeout` 30 s | A hung pod gives the client a 504, not a hang |
| TLS to Keystone | `keystone-transport`: `rootCAs` from the ConfigMap `cirrus-keystone-ca` (a CA is not secret), no `insecureSkipVerify`; `scheme: https`, `passHostHeader: false` | The token crosses to DevStack only over a verified connection. The certificate is checked against the ExternalName host, which is also the `Host` Keystone sees |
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
  `cirrus-attendance`, `cirrus-notifications`, `cirrus-recognition-api` (the Recognition
  read API, not the worker) and `cirrus-teacher-web` (rendered since S03-24), each with a port named `http`, in the namespace `cirrus`. The Middleware references (`cirrus-<name>@kubernetescrd`) include the
  namespace, so a template must build them from `.Release.Namespace`. The pods need
  readiness probes: the chart leaves `probes: {}` empty for now, and without a probe a pod
  counts as ready as soon as it starts. Each Service should carry
  `traefik.ingress.kubernetes.io/service.serverstransport: <namespace>-api-transport@kubernetescrd`.
  The chart reserves `services.<name>.ingress` for this issue. It can template these files
  as they are, because the names are the only coupling.
- **The deployer, per environment (not in git):** Keystone's address and CA are facts of the
  DevStack install, so they are created next to the Secrets, before the gateway manifests:
  `kubectl -n cirrus create service externalname cirrus-keystone --external-name <Keystone host>
  --tcp=443:443`, and `kubectl -n cirrus create configmap cirrus-keystone-ca
  --from-file=ca.crt=<DevStack CA bundle>`. The host must be a name in Keystone's
  certificate. Without the ConfigMap, Traefik cannot verify Keystone and the route fails closed.
- **S03-17 (TLS):** the certificate is the default `TLSStore` ([tlsstore.yaml](tlsstore.yaml))
  with the deployer's Secret `cirrus-gateway-tls`; see "Gateway certificate (S03-17)" below.
  Plain HTTP on :80: [traefik-config.yaml](traefik-config.yaml) sets `ports.web.expose`
  to `{"default": false}`, so the k3s Traefik Service publishes only 443. The security group's
  single TCP/443 rule (the R2 item below, @khalidfaqir) stays as defence in depth.
- **R2, Terraform:** S02-16 deliberately creates no router, external network attachment or
  floating IP, and opens only SSH. Exposure needs a router to the external network, a
  floating IP on `cirrus-general`'s port, and one TCP/443 ingress rule from the classroom
  CIDR. This is not in this change.

## Gateway certificate (S03-17)

Traefik serves one certificate on `websecure`, for every route: the `defaultCertificate` of
the `TLSStore` named `default` ([tlsstore.yaml](tlsstore.yaml)). No Ingress or IngressRoute names
a certificate of its own, and a client that connects by IP address sends no SNI, so every
client gets this one. Without the store, Traefik serves its self-signed `TRAEFIK DEFAULT CERT`,
which every CIRRUS client refuses.

**Decision.** The issuer is a CIRRUS gateway CA made on the integration host with
[scripts/tls/gateway-cert.sh](../../../scripts/tls/gateway-cert.sh), not a public CA (the
floating IP is on a classroom network with no public name) and not cert-manager (one more
controller on the cluster for one certificate).

**The CA is IP-only.** Its name constraints (RFC 5280, critical) permit exactly the floating
IP, with a full mask (/32, or /128 for IPv6), and no DNS name: names under the reserved
`invalid.` are both permitted and excluded, which leaves none. With `serverAuth` only, a
browser that imports the CA trusts it for that one address and nothing else (as far as that
browser enforces name constraints; OpenSSL does, browsers were not tested here). Even a
certificate signed by hand with the CA key, for a DNS name or another address, fails
verification. **Clients must open the gateway by its floating IP**, `https://<floating IP>/`.
`DNS:` arguments are refused, because a DNS name constraint is a subtree (RFC 5280 §4.2.1.10):
a CA for `gateway.example` could also sign `x.gateway.example`. A host name could be added
later, with that limit documented. URI and email SANs are not constrained; TLS clients do not
match a server against them. The CA key stays on that host, outside the repository. The script refuses a directory
unless git answers "not a git repository" for it: inside a clone, a `.git` directory, a clone
owned by another user ("dubious ownership", for example as root) or any other git error are all
refused. Without git, the host must set `CIRRUS_CERT_NO_GIT=1`. The address is not in git: it is
given at issue time as `IP:<floating IP>`.

### Deployer steps, on the integration host

```bash
GW_SANS="IP:<floating IP>"                      # IP only; the script refuses DNS:
CA=/root/cirrus-gateway-ca OUT="$(mktemp -d)"   # CA: kept until the checkpoint ends; OUT: thrown away
mkdir -m 700 "$CA"
sh scripts/tls/gateway-cert.sh ca "$CA" $GW_SANS                 # once: CA valid 30 days (CIRRUS_CA_DAYS, ≤ 90)
sh scripts/tls/gateway-cert.sh issue "$CA" "$OUT" $GW_SANS       # certificate valid 7 days (CIRRUS_CERT_DAYS, ≤ 30)
kubectl -n cirrus create secret tls cirrus-gateway-tls --cert="$OUT/tls.crt" --key="$OUT/tls.key"
rm -rf "$OUT"                                   # the key now lives only in the Secret
kubectl apply -f infrastructure/kubernetes/gateway/tlsstore.yaml
openssl x509 -in "$CA/ca.pem" -noout -fingerprint -sha256    # publish with ca.pem to the clients
```

- Create the Secret **before** the `TLSStore`. A store whose Secret is missing makes Traefik
  log an error and serve its default certificate.
- `issue` checks the certificate against the CA (`openssl verify -x509_strict -purpose
  sslserver`) and against each address (`-verify_ip`) before it succeeds. An address the CA
  was not made for fails there (`permitted subtree violation`), so a typo cannot reach the
  cluster.
- **Renewing** before the 7 days run out: issue again from the same CA into a new `OUT`, then
  `kubectl -n cirrus create secret tls cirrus-gateway-tls --cert=… --key=… --dry-run=client -o yaml | kubectl apply -f -`.
  Clients keep the same CA. A new address needs a new CA (the constraints name the address).
- **Afterwards:** delete `$CA`, the Secret and the store; clients remove the CA.

### Checks on the real gateway (k3s rehearsal and checkpoint)

```bash
curl --cacert "$CA/ca.pem" -sS -o /dev/null -w '%{http_code}\n' https://<floating IP>/   # 200 (teacher UI)
openssl s_client -connect <floating IP>:443 -CAfile "$CA/ca.pem" -verify_return_error -verify_ip <floating IP> </dev/null
curl -m 5 http://<floating IP>/                 # must fail to connect, never print an HTTP answer
kubectl auth can-i get secrets -n cirrus --as=system:serviceaccount:kube-system:traefik   # yes
```

**Port 80.** Without a change, the chart k3s v1.35.10+k3s1 embeds (traefik
`40.1.7+up40.1.0`) publishes the `web` entry point on :80, where Traefik has no router and
answers plain HTTP with its own 404. [traefik-config.yaml](traefik-config.yaml) therefore sets
`ports.web.expose: {"default": false}`. That is the map form this chart reads
(`templates/service.yaml`: `index $config.expose "default"`). The chart has no values schema,
so a misspelt key would be ignored silently; `make gateway-config` pins this one exactly and
fails if it is missing or exposes `web`. Rendered offline with the pinned helm v3.22.1, the
chart and k3s's own `HelmChart` values (both read from the pinned `rancher/k3s` image), the
Traefik Service has ports 80 and 443 without the change and only 443 with it. Traefik still
listens on 8000 inside its pod, reachable only from the cluster network, which no route uses.
The security group's one TCP/443 rule (R2) stays as defence in depth.

Not proven yet, to settle on the k3s rehearsal: that k3s applies the values (ServiceLB then
binds no :80 on `cirrus-general`; `kubectl -n kube-system get svc traefik` lists 443 only, and
`curl -m 5 http://<floating IP>/` cannot connect), that the k3s Traefik accepts the `TLSStore`
in `cirrus`, and that it reloads a replaced Secret without a restart (the check uses the file
provider). Running k3s needs a privileged container, so `make gateway-tls-check` does not.

### Clients trust only this CA

- **Burst uploader (#194):** always pass `--ca-file <ca.pem>` with an `https://<floating IP>`
  `--base-url`. With a CA file, Python's `ssl.create_default_context` loads only that file and
  no system CAs, and it checks the IP. Without it, the uploader uses the system
  CAs and refuses the gateway.
- **Teacher-web in a browser:** the teacher's browser opens `https://<floating IP>/` and calls
  `/api/v1` and `/identity/v3` on the same origin. It accepts the gateway only once the CA is
  imported as a website authority. Compare the SHA-256 fingerprint the deployer published first.
  - Firefox: Settings → Privacy & Security → Certificates → View Certificates → Authorities →
    Import, tick "Trust this CA to identify websites".
  - Chrome or Edge on Windows: `certutil -user -addstore Root ca.pem`; on macOS: `security
    add-trusted-cert -r trustRoot -k ~/Library/Keychains/login.keychain-db ca.pem`; on Linux:
    `certutil -d sql:$HOME/.pki/nssdb -A -t "C,," -n "CIRRUS gateway CA" -i ca.pem`.
  - Never click through a certificate warning: that is the impostor case the CA exists to stop.
  A browser also keeps trusting public CAs; that cannot be switched off for one site. The
  gateway's certificate chains only to the CIRRUS CA, and the CA can sign only the gateway's
  IP. Opened by a host name, even one that resolves to the gateway, the page is refused.

### `make gateway-tls-check`

[gateway_tls_check.py](../../../scripts/gateway/gateway_tls_check.py) issues the IP-only CA
for a fixed address on a private Docker network and the gateway certificate for it, inside
the pinned Python image. There, openssl also signs a "forged" certificate by hand with the
CA key, outside the script, for the address and `gateway.cirrus.test`, a name that resolves to
the gateway. The CA key never leaves that container, and nothing touches the host disk. It runs the pinned Traefik with [check-tls/](check-tls/) three
times, and [tls_cases.py](../../../scripts/gateway/tls_cases.py) probes it from a container
that has only the CA certificate, with `client_context()` from `scripts/tls/tls_probe.py`:

| Run | Expected |
| --- | --- |
| `default` (no store) | the client refuses the self-signed default by IP and by name (`untrusted`); a client verifying nothing gets 200 (the negative control); the default is served whatever the SNI |
| `ip` | `ok` by IP; by the name `gateway.cirrus.test`, `mismatch`; our certificate is served with no SNI, the gateway's name, or an unknown name |
| `forged` | `rejected` by IP and by name (verify error 47: the CA permits no DNS name); served for every SNI |
| every run | plain HTTP on :443 gets Traefik's own 404 and reaches no backend; nothing listens on :80, 8000 or 8443 |

`--mutant` makes one thing wrong, and the check must then fail: `no-store`, `wrong-cert` (the IP
run serves the forged certificate), `listen-80`, `no-hostname` and `no-verify` (broken clients).

## `make gateway-check`

[gateway_check.py](../../../scripts/gateway/gateway_check.py) starts, on a private Docker
network with no outside access, two [sample backends](../../../scripts/gateway/sample_backend.py)
(`a` and `b`, which report who answered) and the pinned Traefik with [check/](check/). The
backends run on the pinned Python image. Then [probe.py](../../../scripts/gateway/probe.py)
sends traffic from a container on the same network:

1. **ready:** the gateway answers `/ping` and has reached both backends.
2. **routing:** every public prefix answers through its own rule, with the path unchanged.
   Unknown paths, look-alikes (`/api/v1/authx`, `/api/v1/recognition/jobsx`) and `/healthz`
   get the gateway's 404, and no backend sees them. Recognition answers `GET` on its three
   read paths, up to the longest contract ID (64 characters). `POST /jobs`, `DELETE` and
   `HEAD` get 404, as do deeper paths (`/jobs/a/b`, `/results/r-1/x`), an empty or trailing
   segment, and IDs outside the contract syntax (`-j`, `j.1`, 65 characters). The Keystone token path answers
   `POST` (the backend's `X-Subject-Token` reaches the client) and `DELETE` (the backend
   receives the `X-Auth-Token` and `X-Subject-Token` the client sent). `GET`, `HEAD`,
   `PATCH`, `PUT` and `OPTIONS` there, deeper paths and other Keystone paths get 404.
   The teacher UI rule answers `GET` on `/`, `/index.html` and `/assets/<file>`; `POST`, `PUT`,
   `DELETE` and `OPTIONS` there, `/mockServiceWorker.js`, `/favicon.ico`, `/.env`, source paths,
   `/assets` itself and deeper asset paths get 404.
   Exactly 1 MiB passes the API limit and 1 MiB + 1 gets 413, on the token path too. On
   attendance, 10 MiB and 10 MiB + 64 KiB pass and 10 MiB + 64 KiB + 1 gets 413. A backend
   that answers too slowly gives a 504 at the response timeout.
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
check's config differs from the Kubernetes one in these places, on purpose:

- an active health check stands in for readiness probes;
- each router sets `X-Cirrus-Route`, so the probe can see which rule matched;
- the response timeout is 5 s, so the check stays short;
- Recognition, Keystone and teacher UI routes go to the same plain-HTTP sample backends, not
  to a Recognition API, to Keystone over TLS or to the nginx of the teacher-web image (whose
  own behaviour `make web-image` probes). The rules are the IngressRoute rules, character
  for character;
- the dial timeout is 1 s instead of 5 s. A stopped container's name stops resolving at once
  on a Docker network, so a dial there fails fast anyway. In Kubernetes a dial goes to a pod
  IP that may only time out, and 5 s keeps a slow node from failing healthy requests.

`make gateway-config` keeps the two in step with each other and with the HTTP contracts,
including these differences. `tests/test_gateway.py` checks that it rejects each change a
review found surviving: TLS off, another ingress class, more buffer memory, a retry, another
dial timeout, and strict prefix matching removed or commented out. It also rejects a
widened method route (POST to Recognition, GET or a prefix on Keystone), plain HTTP or
`insecureSkipVerify` towards Keystone, a header-stripping middleware, an extra or missing
IngressRoute, the teacher UI rule widened to a prefix or to `POST` or pointed at another
Service, the ExternalName argument removed, and the photo limit back at 10 MiB.

Run against the pinned Traefik, the routing phase fails on each of these edits to
`check/dynamic.toml` (one line each): the `Method` dropped from the Recognition rule, the
Keystone rule opened to `PathPrefix(/identity/v3/)`, the photo limit back at 10 MiB, and
`X-Subject-Token` blanked on the identity route. It also showed that `Method(GET)` does not
match `HEAD` on Traefik v3.7.15. With the teacher UI rule widened to
`(Method(GET) || Method(HEAD)) && PathPrefix(/)` (S03-24), routing fails on every unrouted
path and also on `/api/v1/auth`: Traefik orders routers by rule length, so the long catch-all
outranks the shorter Ingress rules. That is why the UI rule lists its files instead of
catching everything that is not an API path.

**What is proven where:** `make gateway-check` proves the Traefik behaviour (routing
semantics, method rules, header pass-through, limits, timeouts, balancing, failover and
rejoin) on the exact Traefik version k3s ships. The Kubernetes objects are checked offline
against that config. The pinned Traefik accepts `--providers.kubernetescrd.allowExternalNameServices=true`
and rejects a misspelled form with "field not found". Applying the objects to a real k3s,
the floating IP path and TLS are left for the real deploy (S03-21) and S03-17. Not proven
yet, to settle on the k3s rehearsal before the Jan 3 integration: that the
`IngressRoute`/`ServersTransport` objects are accepted as written, and the TLS connection
to DevStack Keystone through `cirrus-keystone`. The Traefik reference does not spell out the
`rootCAs: [{configMap: …}]` entry. In review on #180, @ChAoUiv04sh read it in the v3.7.15
source (`getCABlocksFromConfigMap`): a ConfigMap entry, key `tls.ca`, then `ca.crt`. That
matches this manifest, but it is a reading of the source, not a run.

On the rehearsal, also check these two, also from that review:

- **A missing `cirrus-keystone-ca` must fail closed.** Traefik logs an error and still builds
  `keystone-transport` without that CA. Sign-in then fails only because the system CAs do not
  know the DevStack CA. With the ConfigMap deleted, `POST /identity/v3/auth/tokens` must
  fail with a gateway error, never reach Keystone unverified.
- **RBAC:** the k3s Traefik ClusterRole must be able to read ConfigMaps (and ExternalName
  Services) in `cirrus`. Check with `kubectl auth can-i get configmaps -n cirrus
  --as=system:serviceaccount:kube-system:traefik`.
