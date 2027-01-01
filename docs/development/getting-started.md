# Local foundation workflow
Use Linux, WSL2 Linux, or a Linux guest on macOS. Foundation prerequisites: Git, Bash, GNU Make,
Python 3.12+ with venv/pip. Windows native shells are not the supported command environment.
Contract validation checks, including the S01-08 schemas and S01-10 Terraform
interface preflight, require the locked tools; install them before validation:

```sh
python3 -m venv .venv
. .venv/bin/activate
python3 -m pip install --require-hashes -r tests/contracts/requirements.lock
```

See [contract boundaries and examples](../../contracts/README.md).
Run make preflight, make setup, make validate, make test. Setup copies .env.example with mode 0600 if absent;
reruns preserve existing configuration. Setup itself installs no packages or infrastructure.
Preflight reports capabilities only and never certifies DevStack readiness. Optional future tools are reported, not required.
Docker, Terraform, kubectl and cloud/model versions remain unselected until feasibility evidence permits exact locks.

DevStack host selection follows ADR 0002. The five developer PCs run independent issue tests with fixtures or adapters. Record CPU, RAM, free disk and virtualization on the designated integration host;
resource minima must be established with the selected Nova topology and S01-18 host budget.
Linux amd64 Ubuntu 24.04 is the candidate isolated integration host. Other developer architectures need role-specific local test verification.
No full installation or verified alternative exists in this repository yet.

Health now means foundation validation. API/database/cluster health checks will be implemented alongside real components.

## Local application Auth (S02-04)

The [Auth service README](../../services/auth/README.md) describes the local
synthetic Keystone validator, its environment opt-in and the run command.
Auth uses the contract lock above. Run `python3 -m unittest tests.test_auth_rbac -v`
to exercise live loopback HTTP requests with fake credentials and protected
synthetic operations. Keystone and PostgreSQL are unnecessary for this test.

## CI quality gate (S01-11)
`make ci` runs the same gate as the Foundation workflow; any failure fails it, and a check that cannot run fails too:
- locks: every dependency manifest that declares dependencies has a lockfile next to it whose content is checked: pip `requirements*.in`/`.txt` and `pyproject.toml` (main, optional, dependency-group and Poetry dependencies) need a `requirements*.lock` or `*.lock.txt` with pinned, hashed entries; `package.json` a `package-lock.json` (v2/v3, every package with an integrity hash); `go.mod` a `go.sum`; a Terraform module with `required_providers` a `.terraform.lock.hcl` locking each provider with hashes. Lock formats the gate cannot check yet (uv, Poetry, pnpm, Yarn) do not count;
- lint: ruff and shellcheck from digest-pinned images in `infrastructure/versions.toml`, with no network and a read-only mount (Docker required);
- secrets: the clean-clone audit over the working tree, including uncommitted files, and the whole history. A reviewed false positive can be listed in [`docs/security/secret-scan-allowlist.json`](../security/secret-scan-allowlist.json) by its fingerprint, with a reason; any change to that line is scanned again;
- tests: `python3 -m unittest discover -s tests`, and at least one test must actually run (all skipped counts as none).

`make ci-fixtures` proves the gate: it must pass a synthetic project and fail each deliberately invalid copy on the right check ([fixtures](../../tests/fixtures/ci/)).

Local containers: `make up-data`, `make up-events` or `make up-full` start a role profile and `make smoke-<profile>` checks it; see the [Compose README](../../infrastructure/compose/README.md).

## Kafka topics and broker check (S02-11)
[infrastructure/kafka/README.md](../../infrastructure/kafka/README.md) describes the topic catalogue and the consumer-side event check.
`make validate` checks the catalogue against the contracts offline. `make kafka-check` sends valid and invalid events through a throwaway
broker from the pinned image; it needs Docker and the Kafka client lock (`tests/kafka/requirements.lock`) installed in the venv.
`make storage-kafka-ai-check` (S02-14) replays a synthetic upload from stub storage through the same kind of throwaway broker
to a stub recognizer ([tests/integration](../../tests/integration/README.md)); its offline twin runs in `make test`.
`make kafka-reliability-check` (S03-05) replays duplicates, poison records and transient failures through the notifications
groups and the recognition stand-in on a throwaway broker; it also has an offline twin in `make test`.
`make failure-injection-check` (S04-03) pauses and restarts a throwaway broker, SIGKILLs the notifications consumer and
fails Swift reads under the consumers, and checks retries, DLQ records, alerts and single effects; offline twin in `make test`.

## API gateway check (S03-18)
[infrastructure/kubernetes/gateway/README.md](../../infrastructure/kubernetes/gateway/README.md) records the exposure decision
(floating IP + the k3s Traefik ingress, not Octavia) and the routes. `make gateway-check` runs the pinned Traefik in front of two
sample backends in containers: routing, body limits, timeouts, load distribution, failover and rejoin. It needs only Docker.

## TLS in transit (S03-17)
`make tls-check` starts an HTTPS sample service, Kafka and PostgreSQL with TLS only, using a throwaway test CA. It then proves
that verified clients connect, while untrusted certificates, wrong hostnames and plaintext are refused. It needs only Docker;
see [scripts/tls/README.md](../../scripts/tls/README.md) for the design and the settings services should reuse.
`make gateway-tls-check` runs the pinned Traefik with the gateway's default `TLSStore`: a client that trusts only the CIRRUS
gateway CA refuses Traefik's self-signed default and accepts the certificate from `scripts/tls/gateway-cert.sh` by IP. The CA is
IP-only: the client refuses the gateway by name, and refuses a certificate signed by hand for a DNS name. Nothing listens on :80. The deployer steps are in the gateway README, "Gateway certificate (S03-17)".

make clean removes Python caches only. .env and local credentials remain ignored. Inspect git diff before every commit.

## Students and official roster import (S02-05)

The [Students service guide](../../services/students/README.md) documents the
synthetic JSON import, the Students-only PostgreSQL configuration and the
trusted token validator boundary. Install its locked dependencies before
running `make test-postgresql`. The acceptance tests exercise the existing
Students routes over loopback HTTP and use a disposable PostgreSQL cluster.
