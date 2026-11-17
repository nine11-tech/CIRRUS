# ADR 0001 — Minimal executable foundation
Status: accepted for initialization; application framework choices deferred to S01-06/S01-08.
The brief mandates technology and five service boundaries, but not web/backend frameworks.
Use a monorepo and Python 3.12 standard-library checks plus Bash and GNU Make. No third-party runtime dependencies
are needed for this foundation. CI uses Ubuntu 24.04 system Python 3.12 and pins the checkout action by commit.
Foundation accepts Python 3.12+; this is a compatibility range, not a reproducible deployment lock.
The exact local runtime is recorded by preflight. Exact deployment tool locks remain S01-06 work.
Do not choose React/FastAPI, model or deployment versions without feasibility evidence and team review.
This avoids premature locks. Future components require exact runtime/package locks, image digests for amd64/arm64,
Terraform required_version/provider locks, and Hugging Face revision/license/checksum before execution.
Unresolved versions are explicit gaps, never floating deployment defaults.
