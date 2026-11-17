# Local foundation workflow
Use Linux, WSL2 Linux, or a Linux guest on macOS. Foundation prerequisites: Git, Bash, GNU Make,
Python 3.12+ standard library. No pip dependencies. Windows native shells are not the supported command environment.
Run make preflight, make setup, make validate, make test. Setup copies .env.example with mode 0600 if absent;
reruns preserve existing configuration. No packages or infrastructure are installed.
Preflight reports capabilities only and never certifies DevStack readiness. Optional future tools are reported, not required.
Docker, Terraform, kubectl and cloud/model versions remain unselected until feasibility evidence permits exact locks.

DevStack host selection follows ADR 0002. Record RAM, free disk, CPU and virtualization in each readiness report;
resource minima must be established with the chosen topology, not guessed by this foundation.
Linux amd64: candidate Ubuntu 24.04 isolated local host/guest. Linux arm64: unverified.
WSL2 ARM64: foundation checks can run; DevStack systemd, networking, images, KVM/nesting and plugin support unverified.
macOS Intel/Apple Silicon: requires an appropriate local Linux VM; architecture and nested compute remain unverified.
No full installation or verified alternative exists in this repository yet.

Health now means foundation validation. API/database/cluster health checks will be implemented alongside real components.
make clean removes Python caches only. .env and local credentials remain ignored. Inspect git diff before every commit.
