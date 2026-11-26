# Local foundation workflow
Use Linux, WSL2 Linux, or a Linux guest on macOS. Foundation prerequisites: Git, Bash, GNU Make,
Python 3.12+ with venv/pip. Windows native shells are not the supported command environment.
S01-08 contract checks require locked validation tools; install them before validation:

```sh
python3 -m venv .venv
. .venv/bin/activate
python3 -m pip install --require-hashes -r tests/contracts/requirements.lock
```

See [contract boundaries and examples](../../contracts/README.md). No runtime service dependency is selected.
Run make preflight, make setup, make validate, make test. Setup copies .env.example with mode 0600 if absent;
reruns preserve existing configuration. Setup itself installs no packages or infrastructure.
Preflight reports capabilities only and never certifies DevStack readiness. Optional future tools are reported, not required.
Docker, Terraform, kubectl and cloud/model versions remain unselected until feasibility evidence permits exact locks.

DevStack host selection follows ADR 0002. The five developer PCs run independent issue tests with fixtures or adapters. Record CPU, RAM, free disk and virtualization on the designated integration host;
resource minima must be established with the selected Nova topology and S01-18 host budget.
Linux amd64 Ubuntu 24.04 is the candidate isolated integration host. Other developer architectures need role-specific local test verification.
No full installation or verified alternative exists in this repository yet.

Health now means foundation validation. API/database/cluster health checks will be implemented alongside real components.
Local containers: `make up-data`, `make up-events` or `make up-full` start a role profile and `make smoke-<profile>` checks it; see the [Compose README](../../infrastructure/compose/README.md).
make clean removes Python caches only. .env and local credentials remain ignored. Inspect git diff before every commit.
