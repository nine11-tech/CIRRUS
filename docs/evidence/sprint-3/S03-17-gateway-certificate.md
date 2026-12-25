# S03-17 — the gateway certificate on Traefik `websecure`

Issue: [#54](https://github.com/nine11-tech/CIRRUS/issues/54) (TLS in transit), the open S03-17 item
of the S03-18 gateway README. Promised on [#61](https://github.com/nine11-tech/CIRRUS/issues/61#issuecomment-8049268213)
for integration checkpoint 2. Design and deployer steps:
[infrastructure/kubernetes/gateway/README.md](../../../infrastructure/kubernetes/gateway/README.md#gateway-certificate-s03-17).

## What was added

- `scripts/tls/gateway-cert.sh`: `ca` makes the CIRRUS gateway CA (ECDSA P-256, `pathlen:0`,
  `serverAuth` only, name-constrained to the SANs given), `issue` makes the gateway certificate
  (ECDSA P-256, SHA-256, 7 days by default, `serverAuth`, `digitalSignature`, exactly the
  `IP:`/`DNS:` SANs given) and checks it against the CA and each SAN.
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
- `tests/test_gateway_tls.py`: 39 offline tests (the script, the validator, the probe cases
  against local TLS servers, the orchestration).

## Results

Linux only: Docker Engine 29.10.1, linux/amd64, through the `cirrus-s0219:real` runner image
with the Docker socket. Gateway: the pinned `traefik:v3.7.15@sha256:0f61…3368` (the real Traefik,
not the `scripts/tls` sample server). Clients and the generator: the pinned Python 3.12.16 image.
Certificates are synthetic, made for each run on a private internal network (`10.231.<n>.10`,
`gateway.cirrus.test`), and removed with the containers.

`make gateway-tls-check`: PASS, 30 cases, every one as expected. No `cirrus-gwtls-*`
container or network was left.

| Run | Client trusting only the CIRRUS gateway CA | Served certificate (no SNI, the name, an unknown name) | Plain HTTP |
| --- | --- | --- | --- |
| `default` (no store) | by IP and by name: `untrusted` (self-signed); negative control without verification: 200 | `TRAEFIK DEFAULT CERT` each time | :443 Traefik's 404, no backend; :80, 8000, 8443 refused |
| `ip` (IP SAN only) | by IP: `ok`, TLS 1.3, 200; by the DNS name and by `gateway.other.test`: `mismatch` | ours each time | same |
| `dns` (DNS SAN only) | by name: `ok`, TLS 1.3, 200; by IP and by `gateway.other.test`: `mismatch` | ours each time | same |

**Mutants**, live, each one a full run that must fail (all did, exit 1):

| Mutant | Cases that failed |
| --- | --- |
| `no-store`: the ip run without the TLSStore | trusted-ip and both wrong-name cases got `untrusted`; all 3 served cases got `traefik-default` |
| `wrong-cert`: the ip run serves the DNS-only certificate (wrong name) | trusted-ip got `mismatch`, wrong-name-dns got `ok`, served cases got `other` |
| `listen-80`: a plain-HTTP entry point on :80 | `plaintext-80` got `served` (404) in all 3 runs |
| `no-hostname`: the client skips the name/IP check (a wrong SAN accepted) | all 4 wrong-name cases got `ok` |
| `no-verify`: the client verifies nothing | default trusted-ip and trusted-dns got `ok`; all 4 wrong-name cases got `ok` |

Offline, `tests/test_gateway_tls.py` also kills: a TLSStore missing, renamed, in another
namespace, without or with another Secret, or with extra certificates; `insecureSkipVerify`
(true or false) in the store or the check config; a committed Secret object or PEM file; a
`web` entry point or a route without `tls` in check-tls; and a CA without the placeholder
constraint, which then signs `evil.example`. The script refuses a SAN its CA was not made for,
bad addresses and names, wildcards, repeats, out-of-range lifetimes and a non-empty directory.
It accepts a directory only when git answers "not a git repository": a work tree, a `.git`
directory, a clone owned by another uid run as root ("dubious ownership", real git), any other
git error, and git missing (unless `CIRRUS_CERT_NO_GIT=1`) are refused. The old check, where any
git error meant "outside", fails 5 of those 6 tests (review of #200 by @ChAoUiv04sh).

The subject is read with `-nameopt RFC2253` (`CN=CIRRUS gateway,O=CIRRUS`). The default format
differs between OpenSSL versions: the hosted `ubuntu-24.04` runner printed `O = CIRRUS, CN =
CIRRUS gateway`, which OpenSSL 1.1.1f reproduces locally, while 3.5.5 prints `O=CIRRUS, CN=CIRRUS
gateway`. No local image has the runner's OpenSSL 3.0; the `-ext` and curve lines the tests read
are identical on 1.1.1f and 3.5.5. The script matches each SAN with `openssl verify -verify_ip` /
`-verify_hostname` by exit status, not by parsing text.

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
- Browsers. The CA's name constraints were tested with OpenSSL (the script and Python's `ssl`),
  not in Firefox, Chrome or Edge.
- The floating IP or host name itself: @khalidfaqir has not given it yet. The script takes
  either one, or both, at issue time.
