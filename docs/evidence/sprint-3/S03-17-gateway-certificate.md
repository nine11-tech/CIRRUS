# S03-17 — the gateway certificate on Traefik `websecure`

Issue: [#54](https://github.com/nine11-tech/CIRRUS/issues/54) (TLS in transit), the open S03-17 item
of the S03-18 gateway README. Promised on [#61](https://github.com/nine11-tech/CIRRUS/issues/61#issuecomment-8049268213)
for integration checkpoint 2. Design and deployer steps:
[infrastructure/kubernetes/gateway/README.md](../../../infrastructure/kubernetes/gateway/README.md#gateway-certificate-s03-17).

## What was added

- `scripts/tls/gateway-cert.sh`: `ca` makes the CIRRUS gateway CA (ECDSA P-256, `pathlen:0`,
  `serverAuth` only, IP-only: name-constrained to the given IP(s) with a full mask and to no
  DNS name), `issue` makes the gateway certificate (ECDSA P-256, SHA-256, 7 days by default,
  `serverAuth`, `digitalSignature`, exactly the `IP:` SANs given) and checks it against the CA
  and each address. `DNS:` arguments are refused; clients open the gateway by its floating IP.
- `infrastructure/kubernetes/gateway/tlsstore.yaml`: the default `TLSStore`, naming the
  deployer's `kubernetes.io/tls` Secret `cirrus-gateway-tls`.
- `traefik-config.yaml`: `ports.web.expose: {"default": false}`, so the k3s Traefik Service
  no longer publishes plain HTTP on :80.
- `make gateway-config` (`scripts/gateway/manifests.py`) now rejects a `HelmChartConfig` that
  does not hide the `web` port, a missing or renamed
  store, a store without that Secret, `insecureSkipVerify` in any gateway object or check
  config, a committed Secret or PEM data in the gateway directory, and a check config with a
  plain-HTTP entry point.
- `make gateway-tls-check` (`scripts/gateway/gateway_tls_check.py`, `tls_cases.py`,
  `infrastructure/kubernetes/gateway/check-tls/`), also in the `gateway` CI job.
- `scripts/tls/tls_probe.py`: an IP address missing from the certificate (OpenSSL code 64) is
  now `mismatch`, not `rejected`. The first live run found this.
- `tests/test_gateway_tls.py`: 40 offline tests (the script, the validator, the probe cases
  against local TLS servers, the orchestration).

## Results

Linux only: Docker Engine 29.10.1, linux/amd64, through the `cirrus-s0219:real` runner image
with the Docker socket. Gateway: the pinned `traefik:v3.7.15@sha256:0f61…3368` (the real Traefik,
not the `scripts/tls` sample server). Clients and the generator: the pinned Python 3.12.16 image.
Certificates are synthetic, made for each run on a private internal network (`10.231.<n>.10`,
`gateway.cirrus.test`, a network alias of the gateway), and removed with the containers. The
`forged` certificate is signed by hand with the CA key inside the generator, outside
`gateway-cert.sh`, for the gateway's IP and `gateway.cirrus.test`.

`make gateway-tls-check`: PASS, 28 cases, every one as expected. No `cirrus-gwtls-*`
container or network was left.

| Run | Client trusting only the CIRRUS gateway CA | Served certificate (no SNI, the name, an unknown name) | Plain HTTP |
| --- | --- | --- | --- |
| `default` (no store) | by IP and by name: `untrusted` (self-signed); negative control without verification: 200 | `TRAEFIK DEFAULT CERT` each time | :443 Traefik's 404, no backend; :80, 8000, 8443 refused |
| `ip` (the gateway certificate, IP SAN only) | by IP: `ok`, TLS 1.3, 200; by name: `mismatch` | ours each time | same |
| `forged` (signed by hand, IP + DNS SAN) | by IP and by name: `rejected` (verify error 47, permitted subtree violation) | the forged one each time | same |

**Mutants**, live, each one a full run that must fail (all did, exit 1):

| Mutant | Cases that failed |
| --- | --- |
| `no-store`: the ip run without the TLSStore | trusted-ip and by-name got `untrusted`; all 3 served cases got `traefik-default` |
| `wrong-cert`: the ip run serves the forged certificate | trusted-ip and by-name got `rejected`; all 3 served cases got `other` |
| `listen-80`: a plain-HTTP entry point on :80 | `plaintext-80` got `served` (404) in all 3 runs |
| `no-hostname`: the client skips the name/IP check | ip by-name got `ok` |
| `no-verify`: the client verifies nothing | default trusted-ip and by-name, ip by-name, forged-ip and forged-by-name got `ok` |

Offline, `tests/test_gateway_tls.py` also kills: a TLSStore missing, renamed, in another
namespace, without or with another Secret, or with extra certificates; `insecureSkipVerify`
(true or false) in the store or the check config; a committed Secret object or PEM file; a
`web` entry point or a route without `tls` in check-tls. The script refuses `DNS:`, an address
its CA was not made for, bad addresses, repeats, out-of-range lifetimes and a non-empty
directory.

**IP-only CA** (review of #200 by @nine11-tech at e2a94bd). Reproduced first: with the e2a94bd
script, a CA made for `DNS:gateway.example` let `openssl verify` accept a hand-signed
certificate for `x.gateway.example` (a DNS name constraint is a subtree, RFC 5280 §4.2.1.10).
The CA now permits the given IP(s) with a /32 or /128 mask and no DNS name: `DNS:invalid` is
permitted and excluded, which leaves none. `excluded;DNS:.` was tried first and excludes
nothing in OpenSSL 3.5.5; an empty `DNS:` cannot be written with `-addext`. With the CA key used
directly, certificates for `evil.example`, `localhost`, `x.invalid`, `invalid`, `x.localhost`
next to the IP, `127.0.0.2`, `::1`, `::ffff:127.0.0.1`, and a CN of `evil.example` with the right
IP SAN all fail (error 47, or 48 under `invalid.`). Neighbours of an IPv4 /32 and an IPv6 /128
are refused. Hand-made CAs show the reason for each piece: with no DNS entry, `evil.example` is
signed; with the placeholder but no exclusion, `x.invalid` is; with `DNS:gateway.example`,
`x.gateway.example` is. Script mutants, run against a copy of the tree, all fail the tests:
a /24 IPv4 mask (7 failures), a /64 IPv6 mask (2), the DNS exclusion removed (3), and `DNS:`
accepted with the old constraint (13).
It accepts a directory only when git answers "not a git repository": a work tree, a `.git`
directory, a clone owned by another uid run as root ("dubious ownership", real git), any other
git error, and git missing (unless `CIRRUS_CERT_NO_GIT=1`) are refused. The old check, where any
git error meant "outside", fails 5 of those 6 tests (review of #200 by @ChAoUiv04sh).

The subject is read with `-nameopt RFC2253` (`CN=CIRRUS gateway,O=CIRRUS`). The default format
differs between OpenSSL versions: the hosted `ubuntu-24.04` runner printed `O = CIRRUS, CN =
CIRRUS gateway`, which OpenSSL 1.1.1f reproduces locally, while 3.5.5 prints `O=CIRRUS, CN=CIRRUS
gateway`. No local image has the runner's OpenSSL 3.0; the `-ext` and curve lines the tests read
are identical on 1.1.1f and 3.5.5. The script matches each address with `openssl verify
-verify_ip` by exit status, not by parsing text.

## Findings

- **Plain HTTP on :443 is answered, not refused.** Traefik answers a plain HTTP request on
  its TLS entry point with its own `404 page not found`. No route matches, so no backend sees
  it, but the connection is not refused. The check pins this as `gateway-404`, so a change in
  either direction shows.
- **:80 on the real cluster, now closed in the chart values.** The chart k3s v1.35.10+k3s1
  embeds (traefik `40.1.7+up40.1.0`, read from the pinned `rancher/k3s` image's binary; nothing
  downloaded) publishes Traefik's `web` entry point on :80, where Traefik answers the same 404.
  `traefik-config.yaml` now sets `ports.web.expose: {"default": false}`, the map form this
  chart's `templates/service.yaml` reads. The chart has no values schema, so a wrong key would
  be ignored silently. Rendered with the pinned helm v3.22.1, this chart and k3s's own
  `HelmChart` values, the Traefik Service has ports `80 (web), 443 (websecure)` without the
  change and `443 (websecure)` only with it. `make gateway-config` fails when `ports` is removed
  or `web` is exposed (both mutants run on a copy of the real file, both rejected), and
  `tests/test_gateway_tls.py` rejects 7 more variants (bool form, misspelt key, empty map...).
  The security group's single TCP/443 rule (R2) stays as defence in depth.

## Not proven here

- That k3s applies the values on the real host: ServiceLB then binds no :80 on
  `cirrus-general`. Only the chart rendering is proven; k3s needs a privileged container,
  so `make gateway-tls-check` does not run it. Rehearsal: `kubectl -n kube-system get svc
  traefik` lists 443 only, and `curl -m 5 http://<floating IP>/` cannot connect.
- That the k3s Traefik accepts `tlsstore.yaml` and the Secret in `cirrus`, and reloads a
  replaced Secret without a restart. The check uses the file provider with the same
  certificate files. Rehearsal commands are in the gateway README.
- Browsers. The CA's name constraints were tested with OpenSSL (the script, `openssl verify`
  and Python's `ssl`), not in Firefox, Chrome or Edge.
- The floating IP itself: @khalidfaqir has not given it yet. The script takes it at issue time.
  A host name is not supported; adding one later means documenting the subtree limit above.
