# Contributing
Use main with short-lived branches: feat/S01-08-api-contracts, fix/S01-05-preflight, docs/S01-07-foundation.
Use roadmap IDs S01-01 through S04-15, not GitHub issue numbers, as stable identities.
Conventional commits: feat, fix, docs, chore, test, ci; include the roadmap ID when applicable.
Open a PR linked to the canonical issue. Explain behavior, evidence, risks and documentation changes.
One peer must review; privacy/cloud changes require a reviewer familiar with that area. Never self-merge a failing check.
Definition of Done: acceptance criteria and failure cases pass, evidence is linked, CI passes, peer review completes,
contracts/runbooks reflect the change, secrets and biometric data are absent. Cloud work includes rerun and cleanup proof.
Only claim 5/5 reproduction after five independent clean-start runs. Roles remain unassigned until team approval.
No forced pushes to main. Branch protection must be configured by the repository administrator after creation.
