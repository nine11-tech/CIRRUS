# Contributing
Use dev as the shared integration branch. Start short-lived branches from an up-to-date dev:
feat/S01-08-api-contracts, fix/S01-05-preflight, docs/S01-07-foundation.
Open work PRs into dev. Promote reviewed, validated integration checkpoints from dev into main;
main remains the stable baseline. Do not push unfinished feature work directly to either shared branch.

```sh
git fetch origin
git switch dev
git pull --ff-only origin dev
git switch -c feat/S01-08-api-contracts
make validate
make test
make ci
git push -u origin feat/S01-08-api-contracts
```

Use roadmap IDs S01-01 through S04-20, not GitHub issue numbers, as stable identities.
Conventional commits: feat, fix, docs, chore, test, ci; include the roadmap ID when applicable.
Open a PR linked to the canonical issue. Explain behavior, evidence, risks and documentation changes.
One peer must review; privacy/cloud changes require a reviewer familiar with that area. Never self-merge a failing check.
Definition of Done: acceptance criteria and failure cases pass, evidence is linked, CI passes, peer review completes,
contracts/runbooks reflect the change, secrets and biometric data are absent. Cloud work includes rerun and cleanup proof.
Claim release acceptance only after two clean deployments on the designated powerful PC pass every mandatory functional test and the frozen performance targets. R1 Abderrahman, R2 Khalid, R3 Hamza, R4 Anass and R5 Ismail own their roadmap issues.
No forced pushes to main or dev. The repository administrator must configure protection for both branches
to require peer review and the Foundation workflow's validate check; protection is not established by this guide.
