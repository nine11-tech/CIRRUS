# TLS in transit (S03-17)

Every CIRRUS endpoint must accept only TLS, and every client must check who answered.
Here are the reusable parts (a throwaway test CA, Python TLS helpers, server settings for
Kafka and PostgreSQL) and `make tls-check`, which proves them against real servers started
from the pinned images.

```bash
make tls-check        # about two minutes: Docker and the pinned images, nothing else
make test             # includes tests/test_tls.py, offline (needs the OpenSSL 3 CLI)
```

## What `make tls-check` proves

It starts three sample endpoints on a private Docker network with no route out:

| Endpoint | Server | TLS setting |
| --- | --- | --- |
| `https.cirrus.test:8443` | [sample_https_server.py](sample_https_server.py), the shape of a CIRRUS HTTP service | TLS 1.2+ on its only port; no plain-HTTP listener |
| `kafka.cirrus.test:9093` | pinned `apache/kafka` | one `SSL` listener for clients and brokers; the KRaft controller listener is bound to the container's loopback |
| `postgres.cirrus.test:5432` | pinned `postgres` | `ssl=on`, `ssl_min_protocol_version=TLSv1.2`, `pg_hba`: `hostssl … scram-sha-256` and `hostnossl … reject` |

Then it runs these cases against each endpoint. Each case must give exactly the expected outcome:

| Case | Client | Expected |
| --- | --- | --- |
| `trusted` | trusts only the test CA, checks the hostname | connects over TLS 1.3 and the right service answers (HTTP 200, Kafka ApiVersions, a PostgreSQL authentication request) |
| `untrusted-ca` | same client, talking to an impostor whose certificate comes from a second, untrusted CA | `untrusted`: certificate verify failed |
| `hostname-mismatch` | same client, reaching the real server under a name (`*.other.test`) that is not in its certificate | `mismatch` |
| `plaintext` | plain HTTP, Kafka `PLAINTEXT`, PostgreSQL `sslmode=disable` | `refused`: no answer, or PostgreSQL's `pg_hba.conf rejects connection … no encryption`. Any plaintext HTTP status line, 401/404/500 included, counts as `served` and fails the case. The status line is read up to its CRLF however TCP splits it (8 KiB and the socket timeout at most), and a reply that starts with `HTTP/` but stops early is also `served`, never `refused` |
| `control-no-verify` | a client that verifies nothing, talking to the impostor | `ok`: the negative control (below) |
| `port-N-closed` | plaintext on the usual other ports (80, 8080, 9092, 9094) | `unreachable` |

The same cases run three times with different clients:
- [tls_probe.py](tls_probe.py): Python's `ssl` module, as the services use it. It reads the
  exact OpenSSL verification code, so `untrusted` (code 20) and `mismatch` (code 62) are
  told apart.
- [kafka_client_probe.py](kafka_client_probe.py): confluent-kafka (librdkafka), installed from
  the hashed `tests/kafka/requirements.lock`. This is the services' real Kafka client.
- `psql` (libpq, the library under psycopg) with `sslmode=verify-full`.

### Why an impostor, and why the negative control

A test that only checks "the untrusted connection failed" can pass for the wrong reason, for
example a wrong port or a dead server. So [impostor.py](impostor.py) is a working man in the
middle. It terminates TLS with a certificate from the rogue CA, opens its own verified TLS
connection to the real server, and relays the bytes. For PostgreSQL it also handles
`SSLRequest`.
The `control-no-verify` case shows that a client which skips verification really does get a
working connection through it. The `untrusted-ca` rejection is therefore caused by the
client's verification and nothing else.

That is also what a typical mistake looks like: `verify=False`, `CERT_NONE`,
`enable.ssl.certificate.verification=false`, or `sslmode=require`. The offline tests replace the
client with such a broken one and check that the cases fail.

### A finding: PostgreSQL channel binding

`psql` with `sslmode=require` checks no certificate, yet it still refused the impostor with
`SCRAM channel binding check failed`. With SCRAM authentication, libpq's default
`channel_binding=prefer` binds the login to the server certificate it actually received
(`tls-server-end-point`). The real server signed its proof over a different certificate, so
the relay is detected. The check keeps this as its own case (`channel-binding`). The
`control-no-verify` case for PostgreSQL turns channel binding off as well.
Services should use **`sslmode=verify-full` and `channel_binding=require`**: the certificate
check stops impostors, and channel binding still protects the password exchange if the
verification setting is ever weakened.

### Names and the network

The certificates are for `*.cirrus.test` names, using `.test`, the TLD reserved for testing
(RFC 6761). Each container also answers to a `*.other.test` alias that no certificate names,
and that alias is the hostname-mismatch case. The network is `--internal`. The probe container
installs confluent-kafka on the default bridge, then moves to the internal network and leaves
the bridge before any case runs.

## The gateway certificate ([gateway-cert.sh](gateway-cert.sh))

The certificate Traefik serves on `websecure` comes from a separate CA, made on the integration
host, because it must outlive one test run: the CA lasts 30 days (at most 90), each certificate
7 days (at most 30). Unlike `make-test-ca.sh`, the CA key is kept, so a certificate can be
reissued without handing clients a new CA. In return the CA is IP-only and limited to
`serverAuth`: its name constraints permit the gateway's IP with a full mask (/32 or /128) and
no DNS name, so a leaked key could sign nothing else that a TLS client accepts. `DNS:` is
refused, because a DNS constraint is a subtree (a CA for `gateway.example` also signs
`x.gateway.example`). A constraint list without a DNS entry would leave every DNS name
permitted, so names under the reserved `invalid.` are permitted and then excluded, which leaves
none. `tests/test_gateway_tls.py` shows CAs without the entry, or without the exclusion,
signing `evil.example` and `x.invalid`, and the script's CA refusing certificates signed by
hand for a DNS name or another address. Deployer steps,
client trust and `make gateway-tls-check`:
[infrastructure/kubernetes/gateway/README.md](../../infrastructure/kubernetes/gateway/README.md#gateway-certificate-s03-17).

`tls_probe.classify()` reports an IP address that is not in the certificate (OpenSSL code 64)
as `mismatch`, like a host name (code 62). Before this change it was `rejected`.

## The Kafka broker certificate ([kafka-cert.sh](kafka-cert.sh))

S03-22's broker certificate for the release chart, made like the gateway's: a CA the operator
keeps (30 days by default, at most 90), and a broker certificate (7 days, at most 30) issued
from it into `keystore.pem`. That file is the unencrypted PKCS#8 key followed by the
certificate, the format of the Secret `cirrus-kafka-tls`. `ca.pem` becomes the ConfigMap
`cirrus-kafka-ca`. The CA key is never written to the output folder, and folders inside a git
repository are refused. The names are the chart's own: `cirrus-kafka` (the services' and the
topic Job's bootstrap), `cirrus-kafka.cirrus.svc.cluster.local` (the recognition worker's and
KEDA's) and `cirrus-kafka-0.cirrus-kafka.cirrus.svc.cluster.local` (the advertised listener).
`kafka-cert.sh names` prints them, and `make kafka-cert-check` compares them with the rendered
chart.

The CA is DNS-only. Its name constraints permit the two subtrees `cirrus-kafka` and
`cirrus-kafka.cirrus.svc.cluster.local` and exclude every IPv4 and IPv6 address. That has a
limit: a DNS constraint is a subtree, so the CA could also sign `x.cirrus-kafka` or another
pod's name such as `cirrus-kafka-1.cirrus-kafka.cirrus.svc.cluster.local`. Those names resolve
only inside the cluster, to this Service or its pods. A certificate for any other name, for
another namespace or for an IP address does not verify. `tests/test_kafka_cert.py` signs such
certificates by hand with the CA key and pins both behaviours.

`make kafka-cert-check` starts the pinned broker with the environment of the rendered
StatefulSet and the keystore at the chart's path. The services' client (confluent-kafka)
connects by each name when it trusts `ca.pem`. It is rejected when it trusts a rogue CA or dials
a name outside the certificate, and refused over plaintext. An impostor serving a rogue CA's
certificate for the same names is rejected, while `openssl s_client` trusting that rogue CA
verifies it (the control). The probe needs confluent-kafka: by default it installs it from the
hashed lock as `make tls-check` does (PyPI once), or `PROBE_IMAGE=<local image>` names an image
that already has it.

## The test CA ([make-test-ca.sh](make-test-ca.sh))

```bash
sh scripts/tls/make-test-ca.sh --tar https=https.cirrus.test kafka=kafka.cirrus.test \
    rogue-impostor=impostor.cirrus.test > /tmp/certs.tar
```

- **New on every run, and short-lived.** Leaf certificates last one day, the CAs two. There is
  nothing to revoke and nothing to keep.
- **The CA keys are deleted** inside the generator as soon as the server certificates are
  signed. Nothing else can be issued from them.
- **Nothing on the host disk.** `make tls-check` runs the generator in the pinned Python image
  (`--network none`, read-only, as `nobody`). It gets the files back as a tar on stdout and
  copies them into each container with `docker cp` from memory, owned by that server's user
  with mode 0600 for keys. `.gitignore` already ignores `*.pem` and `*.key`. The CI secret scan
  fails on any private key that gets committed, and no certificate or key is in the repo.
- **Strict certificates**: ECDSA P-256 with SHA-256; the CA is `CA:TRUE, pathlen:0`; servers get
  `CA:FALSE`, `serverAuth` only, and a `subjectAltName` with exactly the names given. Modern
  clients ignore the CN for hostname checks. The certificates pass
  `openssl verify -x509_strict -purpose sslserver`.
- Names starting with `rogue-` are signed by the rogue CA. They are only for tests that expect
  a rejection.

## Settings to reuse

**Python services** ([tls_probe.py](tls_probe.py)):
- Clients use `client_context(cafile)`: only the CIRRUS CA, no system CAs, hostname checking,
  TLS 1.2 minimum.
- Servers use `server_context(cert, key)`.
- `context_problems(ctx)` returns why a context is unsafe, and a service's own tests can
  assert that it is empty.
- With the `requests` library, pass `verify=<ca file>`, never `False`.

**Kafka** (`kafka_properties()` in [tls_check.py](tls_check.py)): `listeners` contains only
`SSL` on routable addresses, and `inter.broker.listener.name=SSL`.
`ssl.enabled.protocols=TLSv1.3,TLSv1.2` and `ssl.endpoint.identification.algorithm=https`.
The PEM keystore is the key followed by the certificate, and the PEM truststore is the CA.
Clients: `client_config()` in [kafka_client_probe.py](kafka_client_probe.py).
A multi-node cluster must also put the controller listener on SSL. Here it is single-node
and loopback-only.

**PostgreSQL** (`postgres_args()` and `pg_hba()` in [tls_check.py](tls_check.py)): `ssl=on`,
`ssl_min_protocol_version=TLSv1.2`, and only `hostssl` rules accept TCP connections, followed by
`hostnossl all all all reject`. Clients connect with
`sslmode=verify-full sslrootcert=<ca> channel_binding=require`.

## Carrying this to the cluster (S03-22, not built here)

The Kafka part is now in the release chart: a TLS-only broker, the services' clients through
[services/kafka_tls.py](../../services/kafka_tls.py), the topic Job and KEDA all trust the CA
ConfigMap `cirrus-kafka-ca`. See [infrastructure/kubernetes/README.md](../../infrastructure/kubernetes/README.md).
PostgreSQL and the HTTP endpoints are not done yet.

The real host keeps the same split: a CA issues short-lived server certificates, and every
client trusts only that CA.
- **Issuing**: [cert-manager](https://cert-manager.io/) with a CA `ClusterIssuer`. Its key lives
  only in a Secret in the `cert-manager` namespace. Each endpoint gets one `Certificate`, whose
  `dnsNames` are its in-cluster Service names (for example
  `kafka.cirrus.svc.cluster.local`) and whose `privateKey.algorithm` is ECDSA. cert-manager
  writes `tls.crt`, `tls.key` and `ca.crt` into a `kubernetes.io/tls` Secret and renews before
  expiry.
- **Trust**: the CA certificate (public) goes to every namespace through trust-manager's
  `Bundle`, or through a ConfigMap. Pods mount it read-only and point `client_context()`,
  `ssl.ca.location` and `sslrootcert` at it. No pod trusts the system CA store for internal
  traffic.
- **Keys**: Secrets are mounted read-only, never baked into images or Helm values, and
  readable only by the service's ServiceAccount (RBAC). PostgreSQL accepts a key owned by root
  with mode 0640 or stricter. A Secret volume with `defaultMode: 0440` and the pod's `fsGroup`
  meets that.
- **Rotation**: PostgreSQL rereads its certificate on reload (`pg_reload_conf()`). Kafka
  reloads a changed keystore through `kafka-configs --alter` on the listener's
  `ssl.keystore.location`, or it is restarted. The Python services restart when the Secret
  changes, for example through a checksum annotation in the Helm chart.
- **Gateway (S03-18)**: it terminates external TLS with its own certificate, and it reaches the
  services over this internal TLS with `client_context()`. That certificate is built: see the
  next section.

## Not covered here

- Client certificates (mTLS). The criteria ask for server authentication. `ssl.client.auth`
  and `hostssl … cert` would be the next step.
- Certificate expiry and rotation are only described, not exercised.
- The real hosts and Helm charts are S03-22 (R4).
