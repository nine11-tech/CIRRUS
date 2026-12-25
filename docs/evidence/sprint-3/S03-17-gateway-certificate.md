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
- `make gateway-config` (`scripts/gateway/manifests.py`) now rejects a missing or renamed
  store, a store without that Secret, `insecureSkipVerify` in any gateway object or check
  config, a committed Secret or PEM data in the gateway directory, and a check config with a
  plain-HTTP entry point.
- `make gateway-tls-check` (`scripts/gateway/gateway_tls_check.py`, `tls_cases.py`,
  `infrastructure/kubernetes/gateway/check-tls/`), also in the `gateway` CI job.
- `scripts/tls/tls_probe.py`: an IP address missing from the certificate (OpenSSL code 64) is
  now `mismatch`, not `rejected`. The first live run found this.
- `tests/test_gateway_tls.py`: 33 offline tests (the script, the validator, the probe cases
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
bad addresses and names, wildcards, repeats, out-of-range lifetimes, a non-empty directory and
one inside a git work tree.

## Findings

- **Plain HTTP on :443 is answered, not refused.** Traefik answers a plain HTTP request on
  its TLS entry point with its own `404 page not found`. No route matches, so no backend sees
  it, but the connection is not refused. The check pins this as `gateway-404`, so a change in
  either direction shows.
- **:80 on the real cluster.** The k3s chart publishes Traefik's `web` entry point on :80,
  where Traefik answers the same 404. In the check nothing listens on :80, as in the planned
  exposure. On the cluster only the security group (one TCP/443 rule, R2) refuses it. Check
  this on the k3s rehearsal with `curl -m 5 http://<floating IP>/`.

## Not proven here

- That the k3s Traefik accepts `tlsstore.yaml` and the Secret in `cirrus`, and reloads a
  replaced Secret without a restart. The check uses the file provider with the same
  certificate files. Rehearsal commands are in the gateway README.
- Browsers. The CA's name constraints were tested with OpenSSL (the script and Python's `ssl`),
  not in Firefox, Chrome or Edge.
- The floating IP or host name itself: @khalidfaqir has not given it yet. The script takes
  either one, or both, at issue time.
